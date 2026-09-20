"""把生产 Excel 转换成调度器使用的统一数据模型。

这个模块只负责数据读取、清洗和可加工资格判断，不负责决定任务顺序或最终设备。
公开入口是 :func:`load_product`；其他 ``_`` 开头的函数分别处理一个数据阶段，便于
单独阅读、调试和测试。
"""

import json
import math
import re

import pandas as pd

from data_contract import BLOCKED, DEVICE_NAME_ALIASES, REQUIRED
from provenance import file_sha256


MAX_SHEET_ROWS = 30_000
KNOWN_MACHINE_STATUSES = {'生产中', '空闲'} | BLOCKED

# 时间允许使用“-”“~”“至”作为区间分隔符，也允许日期使用“-”或“/”。
DATETIME_TEXT = r'\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?'
PERIOD_PATTERN = re.compile(rf'({DATETIME_TEXT})\s*[-~至]\s*({DATETIME_TEXT})')

SNAPSHOT_PATTERN = re.compile(rf'设定导出时间[：:]\s*({DATETIME_TEXT})')


class DatasetError(ValueError):
    """表示可以直接反馈给数据提供者的工作簿错误。"""


def text(value):
    """把 Excel 值规范化成用于关联的字符串。

    Excel 经常把编号读成浮点数，例如 ``1001.0``。这里将整数型浮点数还原成
    ``"1001"``，同时把空值统一为 ``""`` 并清理首尾空格。
    """
    if pd.isna(value):
        return ''
    if isinstance(value, (int, float)) and float(value).is_integer():
        return str(int(value))
    return str(value).strip()


def periods(value):
    """解析设备维修/不可用时间单元格。

    支持一个单元格填写一个或多个区间，例如::

        2026-09-10 08:00 - 2026-09-10 09:00；
        2026/09/11 13:30 至 2026/09/11 14:30

    解析过程分为三步：

    1. 用 ``PERIOD_PATTERN`` 找出所有完整的“开始时间 + 分隔符 + 结束时间”；
    2. 删除已经识别的区间和空白/常用分隔符，确认没有遗留文本；
    3. 转换成 ``pd.Timestamp``，检查结束时间晚于开始时间，并按开始时间排序。

    空单元格表示设备没有已知维修区间，返回空列表。任何无法完整识别的内容都会
    报错，而不是只解析其中一部分，以免错误地把维修设备安排进生产计划。
    """
    raw_value = text(value)
    if not raw_value:
        return []

    matched_periods = PERIOD_PATTERN.findall(raw_value)

    # 如果只检查 findall，类似“正确区间 + 未识别文字”的内容会被部分接受。
    # 因此把已匹配区间删除，再清除合法的空白及列表分隔符；仍有字符就说明格式不完整。
    unmatched_text = PERIOD_PATTERN.sub('', raw_value)
    unmatched_text = re.sub(r'[\s,，;；]+', '', unmatched_text)
    if not matched_periods or unmatched_text:
        raise DatasetError(
            '维修时间段无法完整识别，请使用 YYYY-MM-DD HH:MM - YYYY-MM-DD HH:MM。'
        )

    parsed_periods = []
    for start_text, end_text in matched_periods:
        start = pd.Timestamp(start_text)
        end = pd.Timestamp(end_text)
        if end <= start:
            raise DatasetError('维修结束时间必须晚于开始时间。')
        parsed_periods.append((start, end))

    return sorted(parsed_periods)


def safe_records(frame):
    """把 DataFrame 转成可安全写入 JSON 的记录列表。"""
    return json.loads(
        frame.to_json(orient='records', date_format='iso', force_ascii=False)
    )


def _read_workbook(path):
    """读取工作簿，并完成表名、列名和最大行数检查。"""
    with pd.ExcelFile(path) as book:
        missing_sheets = set(REQUIRED) - set(book.sheet_names)
        if missing_sheets:
            raise DatasetError('缺少工作表：' + '、'.join(sorted(missing_sheets)))
        tables = {name: pd.read_excel(book, name) for name in book.sheet_names}

    for sheet_name, required_columns in REQUIRED.items():
        table = tables[sheet_name]
        missing_columns = set(required_columns) - set(table.columns)

        # 历史数据曾使用“设备名称”，内部统一改名后，后续逻辑只处理“设备名”。  显然数据集中3-设备表不会缺少这一列特征
        # if sheet_name == '3-设备表' and '设备名' in missing_columns:
        #     alias = next(
        #         (name for name in DEVICE_NAME_ALIASES if name in table.columns),
        #         None,
        #     )
        #     if alias:
        #         table = table.rename(columns={alias: '设备名'})
        #         tables[sheet_name] = table
        #         missing_columns = set(required_columns) - set(table.columns)

        if missing_columns:
            raise DatasetError(
                sheet_name + ' 缺少列：' + '、'.join(sorted(missing_columns))
            )

    if any(len(table) > MAX_SHEET_ROWS for table in tables.values()):
        raise DatasetError(f'单张工作表最多支持 {MAX_SHEET_ROWS:,} 行。')

    return tables


def _extract_snapshot(tables):
    """从所有表头提取唯一的数据导出时间，作为本次排产快照。"""
    snapshots = set()
    for table in tables.values():
        for column in table.columns:
            match = SNAPSHOT_PATTERN.search(str(column))
            if match:
                snapshots.add(pd.Timestamp(match.group(1)))

    if len(snapshots) != 1:
        raise DatasetError('表头需提供一致的“设定导出时间：YYYY/MM/DD HH:MM”。')
    return next(iter(snapshots))


def _find_device_columns(machine_table):
    """定位名称可能略有差异的设备限制列和维修时间列。"""
    large_chip_column = next(
        (column for column in machine_table if str(column).startswith('不能做4.0')),
        None,
    )
    double_chip_column = next(
        (column for column in machine_table if str(column).startswith('不能做双芯')),
        None,
    )
    downtime_column = next(
        (
            column
            for column in machine_table
            if '维修时间段' in str(column) or '不可用时间段' in str(column)
        ),
        None,
    )

    if not large_chip_column or not double_chip_column:
        raise DatasetError('设备表缺少大芯片或双芯限制列。')

    return large_chip_column, double_chip_column, downtime_column


def _build_machines(machine_table, warnings):
    """将设备表转换成以设备名为键的设备主数据字典。"""
    machine_table = machine_table.copy()
    machine_table['设备名'] = machine_table['设备名'].map(text)
    machine_table = machine_table[machine_table['设备名'] != '']

    large_column, double_column, downtime_column = _find_device_columns(machine_table)
    machines = {}

    for machine_name, rows in machine_table.groupby('设备名', sort=False):
        compared_columns = [
            '设备产能UPH',
            '设备状态',
            large_column,
            double_column,
        ]
        if downtime_column:
            compared_columns.append(downtime_column)

        # 同名重复行的关键字段完全相同可以合并；任一字段不同则无法判断哪条可信。
        has_conflict = len(rows[compared_columns].astype(str).drop_duplicates()) > 1
        first_row = rows.iloc[0]

        uph = pd.to_numeric(first_row['设备产能UPH'], errors='coerce')
        has_valid_uph = (
            pd.notna(uph) and math.isfinite(float(uph)) and float(uph) > 0
        )
        status = text(first_row['设备状态']) or '未知'

        if status not in KNOWN_MACHINE_STATUSES:
            print(
                f'[数据校验-设备状态] {machine_name}: '
                f'状态值"{text(first_row["设备状态"])}"不在已知枚举中'
                '（生产中/空闲/故障/维修/维修中/停机/不可用），本次禁用。',
                flush=True,
            )
            warnings.append(f'{machine_name} 状态未识别，本次禁用。')
            status = '未知'

        if has_conflict:
            conflicting_fields = []
            for column in compared_columns:
                values = rows[column].astype(str).unique()
                if len(values) > 1:
                    conflicting_fields.append(f'{column}({" / ".join(values)})')
            print(
                f'[数据校验-设备冲突] {machine_name}: '
                f'在3-设备表中出现{len(rows)}条记录，以下字段值不一致：'
                f'{"；".join(conflicting_fields)}。已禁用，请核对主数据。',
                flush=True,
            )
            warnings.append(
                f'{machine_name} 存在冲突设备记录，已禁用，请核对主数据。'
            )
            status = '数据冲突'

        if not has_valid_uph:
            warnings.append(f'{machine_name} 缺少正数 UPH，禁止分配。')

        # 限制列要求明确填写 0/1，避免把“是/否”等文本按猜测转换。
        for column in (large_column, double_column):
            if text(first_row[column]) not in {'0', '1'}:
                raise DatasetError(f'{machine_name} 的芯片限制必须为 0 或 1。')

        machines[machine_name] = {
            'id': machine_name,
            'status': status,
            'uph': float(uph) if has_valid_uph else 0,
            'noLarge': text(first_row[large_column]) == '1',
            'noDouble': text(first_row[double_column]) == '1',
            # 数据冲突时不采用任何一条记录的维修时间，整台设备已被禁用。
            'downtimes': (
                periods(first_row[downtime_column])
                if downtime_column and not has_conflict
                else []
            ),
            'stations': [],
        }

    if not machines:
        raise DatasetError('设备表没有有效设备名。')
    return machines


def _build_routes(route_table, machines, warnings):
    """构建路线设备映射和工站设备映射，并记录未登记设备。"""
    route_table = route_table.copy()
    route_table['工艺路线'] = route_table['工艺路线'].ffill()
    route_sets = {}
    unknown_machines = set()

    for _, row in route_table.iterrows():
        route = text(row['工艺路线'])
        station = text(row['工站'])
        if not route or not station:
            continue

        machine_names = [
            name.strip()
            for name in re.split(r'[,，;；\r\n]+', text(row['设备']))
            if name.strip()
        ]
        route_sets.setdefault((route, station), set()).update(machine_names)
        unknown_machines.update(name for name in machine_names if name not in machines)

    routes = {key: sorted(names) for key, names in route_sets.items()}
    station_map = {}
    for (_, station), machine_names in routes.items():
        station_map.setdefault(station, set()).update(
            name for name in machine_names if name in machines
        )

    # 把反向所属关系写回设备，供展示和后续核验使用。
    for station, machine_names in station_map.items():
        for machine_name in machine_names:
            machines[machine_name]['stations'].append(station)

    if unknown_machines:
        print(
            '[数据校验-未登记设备] 工艺路线-设备表引用了'
            f'{len(unknown_machines)}个未在3-设备表中登记的设备名：'
            f'{", ".join(sorted(unknown_machines))}。已排除这些候选。',
            flush=True,
        )
        warnings.append(
            f'路线引用了 {len(unknown_machines)} 个未登记设备名，已排除这些候选。'
        )

    return routes, station_map


def _add_job_ids(frame, source_name):
    """规范化任务标识字段，并检查制造单号和批次组合是否重复。"""
    for column in ('制造单号', '批次', '工艺路线'):
        frame[column] = frame[column].map(text)
    frame['job_id'] = frame['制造单号'] + '#' + frame['批次']

    if frame.duplicated(['制造单号', '批次']).any():
        raise DatasetError(f'{source_name}存在重复制造单号与批次，请核对并去重。')


def _validate_job_rows(frame, source_name):
    """检查 WIP/待排任务的数量、制造单号、批次和工艺路线。"""
    frame['数量'] = pd.to_numeric(frame['数量'], errors='coerce')
    has_valid_quantity = frame['数量'].map(
        lambda value: (
            pd.notna(value) and math.isfinite(float(value)) and value > 0
        )
    ).all()
    has_empty_identity = (frame[['制造单号', '批次', '工艺路线']] == '').any().any()

    if not has_valid_quantity or has_empty_identity:
        raise DatasetError(f'{source_name}存在空标识、空工艺或非正数量。')


def _warn_unregistered_wip(wip, routes, warnings):
    """保留路线主数据未登记的现场 WIP，同时给出人工核对提示。"""
    unregistered_records = []
    for _, row in wip.iterrows():
        machine = row['设备']
        route = row['工艺路线']
        station = row['工站']
        if machine not in routes.get((route, station), []):
            unregistered_records.append(
                f'{machine}(工艺路线={route},工站={station})'
            )

    if unregistered_records:
        print(
            '[数据校验-WIP未登记设备] WIP在制表中以下'
            f'{len(unregistered_records)}条记录的设备未在5-工艺路线-设备表中'
            f'对应(工艺路线,工站)下找到：{"；".join(unregistered_records)}。'
            '保留异常记录，不映射为可派设备。',
            flush=True,
        )
        warnings.append('部分 WIP 设备未登记，保留异常记录，不映射为可派设备。')


def _build_jobs_and_wip(tables, routes, warnings):
    """整理 WIP 和流转表，返回真正需要排产的任务集合。"""
    wip = tables['6-WIP在制表'].copy()
    pending = tables['8-制造单批次流转表'].copy()

    _add_job_ids(wip, 'WIP')
    _add_job_ids(pending, '批次流转')

    # 下一工站为空表示不需要安排下一工序；已存在于 WIP 的批次也不能重复排入。
    pending['下一工站'] = pending['下一工站'].map(text)
    completed_count = int((pending['下一工站'] == '').sum())
    pending = pending[pending['下一工站'] != ''].copy()

    wip_ids = set(wip['job_id'])
    wip_overlap_count = int(pending['job_id'].isin(wip_ids).sum())
    pending = pending[~pending['job_id'].isin(wip_ids)].copy()

    # DataFrame 为空时 all() 为 True，因此空 WIP 合法。
    _validate_job_rows(wip, 'WIP')
    _validate_job_rows(pending, '待排批次')

    wip['设备'] = wip['设备'].map(text)
    wip['投产时间'] = pd.to_datetime(
        wip['投产时间'], format='mixed', errors='coerce'
    )
    if wip['投产时间'].isna().any() or (wip['设备'] == '').any():
        raise DatasetError('WIP 有空设备或无效投产时间。')

    _warn_unregistered_wip(wip, routes, warnings)
    return wip, pending, completed_count, wip_overlap_count


def _merge_priorities(pending, priority_table, warnings):
    """把制造单级优先级合并到批次；同制造单多条记录取最大值。"""
    priority_table = priority_table.copy()
    priority_table['制造单号'] = priority_table['制造单号'].map(text)
    priority_table['优先级'] = pd.to_numeric(
        priority_table['优先级'], errors='coerce'
    )

    has_valid_priority = priority_table['优先级'].map(
        lambda value: pd.notna(value) and math.isfinite(float(value))
    ).all()
    if not has_valid_priority:
        raise DatasetError('优先级必须为有限数值。')

    priority_by_order = priority_table.groupby('制造单号')['优先级'].max()
    pending['优先级'] = pending['制造单号'].map(priority_by_order)
    missing_priority = pending['优先级'].isna()
    pending['优先级'] = pending['优先级'].fillna(0)

    if missing_priority.any():
        missing_orders = sorted(pending.loc[missing_priority, '制造单号'].unique())
        print(
            '[数据校验-优先级缺失] 以下'
            f'{len(missing_orders)}个制造单号在7-优先级表中未找到，'
            f'优先级按0处理：{", ".join(missing_orders)}',
            flush=True,
        )

    warnings.append('优先级沿用当前算法：数字越大越紧急，缺失值按 0 处理。')
    return pending


def _build_product_attributes(tables):
    """构建制造单属性和产品最大芯片尺寸映射；相关表不存在时返回空映射。"""
    orders = tables.get('2-制造单', pd.DataFrame())
    products = tables.get('4-产品表', pd.DataFrame())

    order_by_number = {}
    if {'制造单号', '成品编码', '是否双芯'}.issubset(orders.columns):
        order_by_number = {
            text(row['制造单号']): row for _, row in orders.iterrows()
        }

    max_chip_size_by_product = {}
    if {'产品代码', '芯片尺寸'}.issubset(products.columns):
        for _, row in products.iterrows():
            sizes_in_mm = [
                float(number) / (1000 if unit.lower() in {'um', 'μm'} else 1)
                for number, unit in re.findall(
                    r'(\d+(?:\.\d+)?)\s*(mm|um|μm)',
                    text(row['芯片尺寸']),
                    re.I,
                )
            ]
            if sizes_in_mm:
                product_code = text(row['产品代码'])
                max_chip_size_by_product[product_code] = max(
                    max_chip_size_by_product.get(product_code, 0),
                    max(sizes_in_mm),
                )

    return order_by_number, max_chip_size_by_product


def _job_product_requirements(job, order_by_number, chip_size_by_product):
    """取得任务的最大芯片尺寸和双芯标记；无法关联时返回 None。"""
    order = order_by_number.get(job['制造单号'])
    if order is None:
        return None, None, None

    product_code = text(order['成品编码'])
    chip_size = chip_size_by_product.get(product_code)
    is_double_chip = text(order['是否双芯']) in {'是', '1', 'True'}
    return chip_size, is_double_chip, product_code


def _eligible_machines_for_job(
    job, machines, routes, station_map, chip_size, is_double
):
    """逐台检查路线候选设备，返回可用设备和不可用原因。"""
    allowed = []
    excluded = {}
    route_key = (job['工艺路线'], job['下一工站'])

    for machine_name in routes.get(route_key, []):
        machine = machines.get(machine_name)
        reason = ''
        if machine is None:
            reason = '设备未登记'
        elif machine_name not in station_map.get(job['下一工站'], set()):
            reason = '设备不属于该工站'
        elif machine['status'] in BLOCKED:
            reason = '设备' + machine['status']
        elif machine['uph'] <= 0:
            reason = 'UPH 无效'
        elif machine['noLarge'] and (chip_size is None or chip_size > 4):
            reason = '芯片尺寸不满足或无法核验'
        elif machine['noDouble'] and (is_double is None or is_double):
            reason = '双芯限制不满足或无法核验'

        if reason:
            excluded[machine_name] = reason
        else:
            allowed.append(machine_name)

    return allowed, excluded


def _add_eligible_machines(
    pending, tables, machines, routes, station_map, warnings
):
    """为每个待排任务增加 ``_allowed`` 和 ``_excluded`` 设备资格字段。"""
    order_by_number, chip_size_by_product = _build_product_attributes(tables)
    allowed_rows = []
    excluded_rows = []
    unknown_chip_count = 0

    for _, job in pending.iterrows():
        chip_size, is_double, product_code = _job_product_requirements(
            job, order_by_number, chip_size_by_product
        )

        if chip_size is None:
            unknown_chip_count += 1
            if product_code is None:
                print(
                    f'[数据校验-芯片尺寸] {job["job_id"]}: '
                    f'制造单号"{job["制造单号"]}"未在2-制造单表中找到，'
                    '无法核验芯片尺寸，禁止分配到限制大芯片的设备。',
                    flush=True,
                )
            else:
                print(
                    f'[数据校验-芯片尺寸] {job["job_id"]}: '
                    f'成品编码"{product_code}"未在4-产品表中找到芯片尺寸，'
                    '无法核验，禁止分配到限制大芯片的设备。',
                    flush=True,
                )

        allowed, excluded = _eligible_machines_for_job(
            job, machines, routes, station_map, chip_size, is_double
        )
        allowed_rows.append(allowed)
        excluded_rows.append(excluded)

    pending['_allowed'] = allowed_rows
    pending['_excluded'] = excluded_rows

    if unknown_chip_count:
        warnings.append(
            f'{unknown_chip_count} 个批次无法核验芯片尺寸，'
            '禁止分配到限制大芯片的设备。'
        )

    return pending.sort_values(
        ['优先级', 'job_id'], ascending=[False, True]
    ).reset_index(drop=True)


def load_product(path):
    """加载生产工作簿，返回调度器可以直接消费的数据模型。

    主流程只做编排，各步骤的输入输出如下：

    ``Excel -> tables -> snapshot/machines/routes -> wip/pending``
    ``-> priorities -> eligible machines -> product data``

    返回值中的主要字段：

    - ``pending``：已经合并优先级，并带 ``_allowed/_excluded`` 的待排任务；
    - ``wip``：快照时刻已经投产的任务；
    - ``machines``：设备状态、UPH、产品限制、维修时间和所属工站；
    - ``routes``：``(工艺路线, 工站) -> 路线配置设备``；
    - ``station_map``：``工站 -> 已在设备表登记的设备``；
    - ``snapshot``：所有排产时间计算的起点；
    - ``warnings/counts/source``：数据质量提示、统计和输入文件指纹。
    """
    warnings = []

    tables = _read_workbook(path)   # tables是一个字典，一个name对应一张表 

    snapshot = _extract_snapshot(tables)  # 排产表到处的唯一时间，后面排的订单肯定要比这个晚

    # 返回一个以“设备名”为键的字典（如 {"M1": {"id": "M1", "status": "空闲", "uph": 120.0, "noLarge": False, ...}}）。
    machines = _build_machines(tables['3-设备表'], warnings)   # 预留了一个工站的key，给后面读5-工艺路线设备表流出要填的内容

    # 解析工艺路线表，打通“工艺/工站”与“设备”的双向映射，并剔除未登记的非法机台。  一个设备可能会对应多个工站
    routes, station_map = _build_routes(         
        tables['5-工艺路线-设备表'], machines, warnings
    )

    # 拆分并清洗“在制任务（WIP）”与“待排产任务（Pending）”，剔除已完工及重复下发的工单，确保排产任务池干净且不冲突。
    # 交付清洗后的 wip（用于推算机台释放时间）、pending（真正要排的任务池），以及两项剔除指标统计
    wip, pending, completed_count, wip_overlap_count = _build_jobs_and_wip(
        tables, routes, warnings
    )

    # 将制造单级别的紧急程度权重（优先级数值）匹配并灌注到待排产的每个批次任务中，作为算法决定排产先后的核心排序依据。
    pending = _merge_priorities(pending, tables['7-优先级'], warnings)

    # 根据任务的工艺需求与产品的物理限制（大芯片、双芯片），为每个待排批次筛选出合法的“可用机台白名单（_allowed）”与“不可用机台黑名单（_excluded）”，并完成对待排池的最终排序。
    pending = _add_eligible_machines(
        pending, tables, machines, routes, station_map, warnings
    )

    return {
        'pending': pending,
        'wip': wip,
        'machines': machines,
        'routes': routes,
        'station_map': {
            station: sorted(machine_names)
            for station, machine_names in station_map.items()
        },
        'snapshot': snapshot,
        'warnings': warnings,
        'source': {'sha256': file_sha256(path)},
        'sheets': [
            {'name': name, 'rows': len(table)} for name, table in tables.items()
        ],
        'counts': {
            'machines': len(machines),
            'pending': len(pending),
            'wip': len(wip),
            'completedExcluded': completed_count,
            'wipExcluded': wip_overlap_count,
        },
    }


def scheduler_args(data):
    """把统一数据模型转换成现有调度函数的位置参数，保持调用接口不变。"""
    machines = data['machines']
    return (
        data['pending'],
        data['routes'],
        data['station_map'],
        {name: machine['uph'] for name, machine in machines.items()},
        {name: machine['status'] for name, machine in machines.items()},
        {name: list(machine['downtimes']) for name, machine in machines.items()},
        data['wip'],
    )



"""
对于上面
wip, pending, completed_count, wip_overlap_count = _build_jobs_and_wip(
    tables, routes, warnings
)的说明

# 1. wip 是一个标准的 pandas.DataFrame
wip = pd.DataFrame({
    'job_id': ['MO260901#01', 'MO260902#01'],
    '制造单号': ['MO260901', 'MO260902'],
    '批次号': ['01', '01'],
    '工艺路线': ['LINE_A', 'LINE_B'],
    '工站': ['DB1', 'DS'],
    '设备': ['DB-101', 'DS-01'],
    '投产时间': [pd.Timestamp('2026-09-18 09:30:00'), pd.Timestamp('2026-09-18 10:00:00')],
    '数量': [500, 1000],
})

# 2. pending 同样是一个 pandas.DataFrame（已剔除完工和 WIP 冲突）
pending = pd.DataFrame({
    'job_id': ['MO260903#01', 'MO260904#02'],
    '制造单号': ['MO260903', 'MO260904'],
    '批次号': ['01', '02'],
    '工艺路线': ['LINE_A', 'LINE_C'],
    '当前工站': ['DB1', 'WF'],
    '下一工站': ['OVEN', 'NT'],  # 绝对不会有空值（空值已被提前过滤）
    '数量': [800, 2000],
})

# 3. completed_count 是一个纯整数 int
completed_count = 15  # 代表有 15 行因 '下一工站' 为空被丢弃

# 4. wip_overlap_count 是一个纯整数 int
wip_overlap_count = 3  # 代表有 3 行在 pending 里因为跟 wip 重复而被剔除
"""

"""
pending = _add_eligible_machines(
        pending, tables, machines, routes, station_map, warnings
    )

[
    {
        'job_id': 'MO2026-001#01',
        '制造单号': 'MO2026-001',
        '批次号': '01',
        '工艺路线': '路线_A',
        '当前工站': 'DS',
        '下一工站': 'DB1',
        '数量': 500,
        '优先级': 10.0,
        '_allowed': ['DB-105'],               # 可以上的可用设备白名单
        '_excluded': ['DB-101', 'DB-104']      # 受限/故障被剔除的设备黑名单
    },
    {
        'job_id': 'MO2026-002#01',
        '制造单号': 'MO2026-002',
        '批次号': '01',
        '工艺路线': '路线_A',
        '当前工站': 'WF',
        '下一工站': 'NT',
        '数量': 1200,
        '优先级': 0.0,
        '_allowed': ['NT-02', 'NT-03', 'NT-04'],
        '_excluded': ['NT-01']
    }
]

1. routes（工艺路线 + 工站 $\rightarrow$ 可用设备列表）
键是一个元组 (工艺路线, 工站)，值是排好序的设备名称列表：
routes = {
    ('路线_A', 'WF'): ['WF-01'],
    ('路线_A', 'NT'): ['NT-01', 'NT-02', 'NT-03', 'NT-04', 'NT-05', 'NT-06', 'NT-07', 'NT-08', 'NT-09'],
    ('路线_A', 'DS'): ['DS-01', 'DS-02', 'DS-03', 'DS-04', 'DS-05', 'DS-06', 'DS-07', 'DS-08', 'DS-09', 'DS-10', 'DS-11', 'DS-13', 'DS-14', 'DS-15', 'DS-16', 'DS-来料已划'],
    ('路线_A', 'DB1'): ['DB-101', 'DB-104', 'DB-105', 'RD-DB01', 'RD-DB02', '...'],
    ('路线_A', 'OVEN'): ['RD-ONEN03', 'RD-ONEN05']
}

2. station_map（工站 $\rightarrow$ 合法设备集合/列表）
键是单纯的 工站名，值是该工站下归属的设备集合（已自动剔除未在设备表登记的设备）：
station_map = {
    'WF': {'WF-01'},
    'NT': {'NT-01', 'NT-02', 'NT-03', 'NT-04', 'NT-05', 'NT-06', 'NT-07', 'NT-08', 'NT-09'},
    'DS': {'DS-01', 'DS-02', 'DS-03', 'DS-04', 'DS-05', 'DS-06', 'DS-07', 'DS-08', 'DS-09', 'DS-10', 'DS-11', 'DS-13', 'DS-14', 'DS-15', 'DS-16'},
    'DB1': {'DB-101', 'DB-104', 'DB-105', 'RD-DB01', 'RD-DB02', '...'},
    'OVEN': {'RD-ONEN03', 'RD-ONEN05'}
}

routes 精确到“具体走哪条工艺路线的哪个工站该用哪些设备”；

station_map 则是把所有路线里的工站设备汇总去重，建立纯粹的“工站到设备”的归属地图。
"""