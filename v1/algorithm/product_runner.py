"""算法产品入口：校验数据集，或运行排产并生成结果文件。

命令行提供两个动作：

``validate``
    只读取和校验数据，生成 ``metadata.json`` 与 ``dashboard.json``。

``run``
    运行快速/均衡策略，独立核验结果，并生成 Excel、甘特图、JSON 和 ZIP。

前后端把本文件作为子进程执行，因此标准输出用于运行日志，进度通过原子替换的
``progress.json`` 传递。
"""

import argparse
import json
import os
from pathlib import Path
import time
import zipfile

import pandas as pd

from decoder import SCHEDULE_COLUMNS, initial_occupancy
from objective import WEIGHTS, score_schedule
from product_data import (
    REQUIRED,
    DatasetError,
    load_product,
    safe_records,
    scheduler_args,
)
from provenance import engine_info
from validation import validate_result
import shift_mes
import order_mes
from workbook_format import SUMMARY_WORKBOOK_VERSION, format_summary_workbook


STRATEGY_QUICK = 'quick'
STRATEGY_BALANCED = 'balanced'
PLANNING_HORIZON_DAYS = 7

PRODUCT_SA_OPTIONS = {
    'initial_temperature': 1000,
    'cooling_rate': 0.95,
    'min_temperature': 1,
    'iterations_per_temp': 30,
    'max_seconds': 1.0,
    'early_stop_iterations': 40,
    'random_seed': 42,
    'max_iterations': None,
}

UNSCHEDULED_COLUMNS = [
    'job_id',
    '制造单号',
    '批次',
    '工艺路线',
    '下一工站',
    '数量',
    '未排原因',
]


def dump(path, data):
    """以 UTF-8 写入严格 JSON；时间等特殊对象使用字符串表示。"""
    Path(path).write_text(
        json.dumps(
            data,
            ensure_ascii=False,
            allow_nan=False,
            default=str,
        ),
        encoding='utf-8',
    )


def progress(output_directory, percent, stage, message):
    """原子更新进度文件，避免读取方看到只写了一半的 JSON。"""
    temporary = output_directory / 'progress.tmp'
    dump(
        temporary,
        {
            'percent': percent,
            'stage': stage,
            'message': message,
        },
    )
    temporary.replace(output_directory / 'progress.json')


def metadata(data):
    """构建数据集概况，不包含完整设备和任务明细。"""
    warning_count = len(data['warnings'])
    stations = sorted(
        set(data['station_map']) | set(data['pending']['下一工站'])
    )
    return {
        'snapshot': str(data['snapshot']),
        'counts': data['counts'],
        'warnings': data['warnings'],
        'source': data.get('source', {}),
        'sheets': data['sheets'],
        'stations': stations,
        'formatCheck': {
            'status': 'warning' if warning_count else 'passed',
            'warningCount': warning_count,
            'checkedSheets': len(data['sheets']),
            'requiredSheets': list(REQUIRED),
        },
    }


def _dashboard_machines(data, machine_ready):
    """把内部设备结构转换成面向结果读取方的设备列表。"""
    rows = []
    for name, machine in data['machines'].items():
        machine_wip = data['wip'][data['wip']['设备'] == name]
        rows.append(
            {
                **machine,
                'ready': str(machine_ready[name]),
                'wipCount': len(machine_wip),
                'route': (
                    str(machine_wip.iloc[-1]['工艺路线'])
                    if len(machine_wip)
                    else ''
                ),
                'downtimes': [
                    [str(start), str(end)]
                    for start, end in machine['downtimes']
                ],
            }
        )
    return rows


def _dashboard_jobs(data):
    """把待排任务转换成轻量列表，同时保留候选与排除原因。"""
    rows = []
    for _, job in data['pending'].iterrows():
        rows.append(
            {
                'id': job['job_id'],
                'station': job['下一工站'],
                'route': job['工艺路线'],
                'quantity': float(job['数量']),
                'priority': float(job['优先级']),
                'candidates': job['_allowed'],
                'excluded': job['_excluded'],
            }
        )
    return rows


def dashboard(data):
    """构建校验后的完整数据快照，尚不包含排产结果。"""
    arguments = scheduler_args(data)
    machine_ready, initial_wip = initial_occupancy(
        data['wip'],
        arguments[3],
        data['snapshot'],
    )
    return {
        **metadata(data),
        'machines': _dashboard_machines(data, machine_ready),
        'jobs': _dashboard_jobs(data),
        'wip': safe_records(data['wip']),
        'initialWip': safe_records(initial_wip),
        'schedule': [],
        'unscheduled': [],
    }


def _configure_plotting(output_directory):
    """在导入 matplotlib 绘图模块前配置无界面后端和可写缓存目录。"""
    os.environ.setdefault('MPLBACKEND', 'Agg')
    os.environ.setdefault('MPLCONFIGDIR', str(output_directory / 'plot-cache'))

    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    installed_fonts = {font.name for font in font_manager.fontManager.ttflist}
    preferred_fonts = [
        'SimHei',
        'Hiragino Sans GB',
        'Heiti SC',
        'Noto Sans CJK SC',
        'Microsoft YaHei',
    ]
    selected_font = next(
        (font for font in preferred_fonts if font in installed_fonts),
        'DejaVu Sans',
    )
    plt.rcParams['font.sans-serif'] = [selected_font]


def _select_run_data(data, station):
    """按可选工站缩小待排集合，并生成调度器位置参数。"""
    if station:
        selected_pending = data['pending'][
            data['pending']['下一工站'] == station
        ].copy()
        data = {**data, 'pending': selected_pending}

    arguments = list(scheduler_args(data))
    stations = sorted(set(data['pending']['下一工站']))
    return data, arguments, stations


def _run_station(strategy, arguments, station, snapshot, sa_options):
    """根据策略名称运行一个工站；两种策略共享同一个解码器。"""
    from scheduler_heuristic import schedule_station as quick_schedule
    from scheduler_sa import schedule_station as balanced_schedule

    planning_horizon_end = pd.Timestamp(snapshot) + pd.Timedelta(
        days=PLANNING_HORIZON_DAYS
    )
    if strategy == STRATEGY_BALANCED:
        return balanced_schedule(
            *arguments,
            station,
            snapshot,
            planning_horizon_end=planning_horizon_end,
            **sa_options,
        )
    return quick_schedule(
        *arguments,
        station,
        snapshot,
        planning_horizon_end=planning_horizon_end,
    )


def _unscheduled_with_reasons(station_result):
    """把独立的未排原因映射回未排任务表。"""
    unscheduled = station_result['unscheduled_jobs'].copy()
    reason_by_job = {
        row['job_id']: row['未排原因']
        for row in station_result['unscheduled_reasons'].to_dict('records')
    }
    unscheduled['未排原因'] = (
        unscheduled['job_id']
        .map(reason_by_job)
        .fillna('无满足约束的设备')
    )
    return unscheduled


def _station_output_files(
    station_result,
    station,
    station_index,
    snapshot,
    output_directory,
):
    """导出一个工站的 Excel 和可选甘特图，返回结果文件索引。"""
    from output import export_schedule, plot_gantt

    stem = f'station-{station_index + 1:03d}'
    workbook_path = output_directory / f'{stem}.xlsx'
    image_path = output_directory / f'{stem}.png'
    export_schedule(station_result, station, str(workbook_path))
    plot_gantt(station_result, snapshot, str(image_path))

    files = [
        {
            'id': workbook_path.name,
            'name': f'{station}_排产方案.xlsx',
            'kind': 'xlsx',
            'station': station,
        }
    ]
    if image_path.exists():
        files.append(
            {
                'id': image_path.name,
                'name': f'{station}_甘特图.png',
                'kind': 'png',
                'station': station,
            }
        )
    return files


def _reserve_shared_machines(station_result, machine_unavailable):
    """把已排任务写入共享设备日历，使后续工站不能占用同一时间段。"""
    for _, row in station_result['schedule'].iterrows():
        machine_unavailable.setdefault(row['设备'], []).append(
            (row['开始时间'], row['完成时间'])
        )


def _combine_frames(frames, columns=None):
    """合并同类工站结果；没有数据时返回带可选表头的空 DataFrame。"""
    if frames:
        return pd.concat(frames, ignore_index=True)
    return pd.DataFrame(columns=columns)


def _write_summary_workbook(
    output_directory,
    schedule,
    initial_wip,
    unscheduled,
):
    """写入跨工站汇总工作簿。"""
    summary_path = output_directory / 'summary.xlsx'
    with pd.ExcelWriter(summary_path, engine='openpyxl') as writer:
        schedule.to_excel(writer, sheet_name='全部排产', index=False)
        initial_wip.to_excel(writer, sheet_name='初始WIP', index=False)
        unscheduled.drop(
            columns=['_allowed', '_excluded'], errors='ignore'
        ).to_excel(writer, sheet_name='未排产任务', index=False)
        format_summary_workbook(writer.book)
    return summary_path


def _build_run_info(data, strategy, requested_station, stations, options, station_stats):
    """记录输入、引擎、参数、评分口径和本次搜索结果。"""
    return {
        'input': data.get('source', {}),
        'engine': engine_info(),
        'snapshot': str(data['snapshot']),
        'config': {
            'strategy': strategy,
            'station': requested_station,
            'stationOrder': stations,
            'sa': options if strategy == STRATEGY_BALANCED else None,
            'weights': WEIGHTS,
        },
        'stations': station_stats,
        'scope': '仅安排批次的下一工站；排产窗口为快照后 7 天；不代表整单交付。',
        'planningHorizonDays': PLANNING_HORIZON_DAYS,
        'metricNotes': {
            'utilization': (
                '各工站从快照至最后新排任务完成，包含 WIP；共享设备不可跨工站累加。'
            ),
            'workload': (
                '评分仅统计新任务加工时长标准差，沿用该工站设备集合，不含 WIP。'
            ),
            'reproducibility': (
                '限时搜索即使种子相同，迭代次数也可能不同；固定迭代请关闭时间限制。'
            ),
        },
    }


def _write_result_archive(output_directory, files):
    """把所有结果文件和文件索引打包成 ZIP。"""
    with zipfile.ZipFile(
        output_directory / 'results.zip',
        'w',
        zipfile.ZIP_DEFLATED,
    ) as archive:
        for file_info in files:
            archive.write(output_directory / file_info['id'], file_info['id'])
        archive.writestr(
            '文件索引.json',
            json.dumps(files, ensure_ascii=False),
        )


def run(data, out, strategy, station, sa_options=None):
    """运行选定范围的排产，并在输出目录生成全部结果文件。

    全工站模式按工站名称排序逐一运行。一个工站排完后，其新任务区间会加入共享设备
    不可用日历，从而约束后续工站。这里仍然只安排每个批次的“下一工站”。
    """
    # ------------------ 1. 运行环境初始化与绘图配置 ------------------
    # 启动高精度计时器，创建结果输出文件夹，并统一初始化甘特图和图表绘制参数
    started = time.monotonic()
    output_directory = Path(out)
    output_directory.mkdir(parents=True, exist_ok=True)
    _configure_plotting(output_directory)

    # ------------------ 2. 待排数据切片与算子参数装配 ------------------
    # 按指定工站或全厂范围切分待排集合，合并算法超参数，并推算车间在制占用路障（initial_wip）
    data, arguments, stations = _select_run_data(data, station)
    options = {**PRODUCT_SA_OPTIONS, **(sa_options or {})}

    # 字典，格式如 {'DB-101': Timestamp('2026-09-18 11:30:00'), ...}
    # Pandas DataFrame，记录了每一笔在制任务占机台的明细（机台名、工单路线、加工量、占用起止时间段）。
    _, initial_wip = initial_occupancy(
        data['wip'],
        arguments[3],
        data['snapshot'],
    )

    # ------------------ 3. 全局容器与度量评估模块准备 ------------------
    # 声明存放各工站排产计划、未排明细、工站指标、设备指标和衍生文件的汇总容器
    schedules = []
    unscheduled_frames = []
    metric_frames = []
    machine_metric_frames = []
    files = []
    station_stats = []

    from metrics import evaluate_schedule

    # ------------------ 4. 核心调度循环：工站逐站推进与共享设备互斥锁定 ------------------
    # 遍历工站执行算法解码，收集甘特计划与评价指标，并将占用区间回写到共享机台日历防止撞车
    for station_index, station_name in enumerate(stations):
        # 4.1 更新计算进度并打印控制台状态
        progress(
            output_directory,
            10 + int(75 * station_index / max(1, len(stations))),
            'scheduling',
            f'正在安排 {station_name} 工站（{station_index + 1}/{len(stations)}），'
            '计算设备分配并生成工站文件',
        )
        print(
            f'工站 {station_index + 1}/{len(stations)} {station_name}',
            flush=True,
        )

        # 4.2 调用底层启发式或退火求解器，生成当前工站的任务排产方案
        station_result = _run_station(
            strategy,
            arguments,
            station_name,
            data['snapshot'],
            options,
        )
        schedules.append(station_result['schedule'])
        unscheduled_frames.append(_unscheduled_with_reasons(station_result))

        # 4.3 计算并记录工站级 KPI（交期、负荷）与单台设备利用率指标
        station_metrics, machine_metrics = evaluate_schedule(
            station_result, data['snapshot']
        )
        station_metrics.insert(0, '工站', station_name)
        metric_frames.append(station_metrics)
        if not machine_metrics.empty:
            machine_metrics.insert(0, '工站', station_name)
            machine_metric_frames.append(machine_metrics)

        # 4.4 对工站排产解的质量进行量化打分，封存优化轨迹
        score, components = score_schedule(station_result, data['snapshot'])
        station_stats.append(
            {
                'station': station_name,
                'score': score,
                'components': components,
                'sa': station_result.get('sa_info'),
            }
        )

        # 4.5 生成并导出当前工站的独立甘特图和单站报表文件
        files.extend(
            _station_output_files(
                station_result,
                station_name,
                station_index,
                data['snapshot'],
                output_directory,
            )
        )

        # 4.6 跨工站设备防撞车：将当前工站占用的共享机台时间段划入不可用日历，约束后续工站
        _reserve_shared_machines(station_result, arguments[5])

    # ------------------ 5. 跨站计划大拼表与工业级硬约束终审 ------------------
    # 纵向拼接所有工站的产出表，并对设备资质、在制工序重叠、维修窗口避让与工单守恒做全面硬校验
    schedule = _combine_frames(schedules, SCHEDULE_COLUMNS)
    unscheduled = _combine_frames(unscheduled_frames, UNSCHEDULED_COLUMNS)
    metrics = _combine_frames(metric_frames)
    machine_metrics = _combine_frames(machine_metric_frames)

    # ------------------ 6. 全局 Excel 汇总报表与审计复现文件持久化 ------------------
    # 输出多 Sheet 完整排产大表，并将算法参数、环境快照及收敛数据封存为 run-info.json
    progress(
        output_directory,
        85,
        'checking',
        '正在核验设备资格、维修窗口、在制占用与任务守恒',
    )
    validate_result(data, schedule, unscheduled, initial_wip)

    progress(
        output_directory,
        92,
        'exporting',
        '正在生成汇总工作簿、结果摘要与下载包',
    )
    summary_path = _write_summary_workbook(
        output_directory,
        schedule,
        initial_wip,
        unscheduled,
    )
    files.insert(
        0,
        {
            'id': summary_path.name,
            'name': '全部工站排产汇总.xlsx',
            'kind': 'xlsx',
            'station': '',
        },
    )

    run_info = _build_run_info(
        data,
        strategy,
        station,
        stations,
        options,
        station_stats,
    )
    dump(output_directory / 'run-info.json', run_info)
    files.append(
        {
            'id': 'run-info.json',
            'name': '运行口径与复现信息.json',
            'kind': 'json',
            'station': '',
        }
    )

    # ------------------ 7. 前端看板数据封装、全量归档打包与结果返回 ------------------
    # 将结果清洗转为标准 JSON 结构，计算总 KPI 概览，将全套产出打包为 zip 压缩包后交付上层
    result = dashboard(data)
    result.update(
        summaryWorkbookVersion=SUMMARY_WORKBOOK_VERSION,
        schedule=safe_records(schedule),
        unscheduled=safe_records(
            unscheduled.drop(columns=['_allowed', '_excluded'], errors='ignore')
        ),
        metrics=safe_records(metrics),
        machineMetrics=safe_records(machine_metrics),
        runInfo=run_info,
        files=files,
        summary={
            'scheduled': len(schedule),
            'unscheduled': len(unscheduled),
            'machinesUsed': int(schedule['设备'].nunique()),
            'duration': round(time.monotonic() - started, 2),
            'violations': 0,
            'strategy': strategy,
        },
    )
    dump(output_directory / 'result.json', result)
    _write_result_archive(output_directory, files)
    print(json.dumps(result['summary'], ensure_ascii=False), flush=True)
    return result


def _argument_parser():
    """定义算法子进程命令行参数。"""
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['validate', 'run'])
    parser.add_argument('dataset')
    parser.add_argument('output')
    parser.add_argument(
        '--strategy',
        choices=[STRATEGY_QUICK, STRATEGY_BALANCED],
        default=STRATEGY_QUICK,
    )
    parser.add_argument('--station', default='')
    parser.add_argument(
        '--sa-iterations', #sa是模拟退火stimulated annealing的缩写
        type=int,
        help='固定迭代上限，设置后关闭限时停止（仍可能提前收敛）',
    )
    parser.add_argument('--sa-seed', type=int, default=42)
    return parser


def _enrich_source_from_metadata(data, dataset_path):
    """在输入哈希一致时，补充同目录 metadata 中的表版本信息。"""
    metadata_path = Path(dataset_path).parent / 'metadata.json'
    if not metadata_path.is_file():
        return

    saved_metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
    saved_hash = saved_metadata.get('source', {}).get('sha256')
    if saved_hash == data['source']['sha256']:
        data['source']['tables'] = saved_metadata.get('sourceTables', {})


def mes_schedule_records(frame, time_columns):
    """把 Excel 使用的北京时间转换为 JSON 时间戳。"""
    api_frame = frame.copy()
    for column in time_columns:
        api_frame[column] = pd.to_datetime(api_frame[column]).dt.tz_localize('Asia/Shanghai')
    return safe_records(api_frame)


def run_shift_mes(data, out):
    """沿六工站排产，复用系统结果表与下载接口。"""
    started = time.monotonic()
    progress(out, 25, 'scheduling', '按班产能安排 DB、WB、MD、TP、CP、TS')
    try:
        plan = shift_mes.schedule_rows(data['rows'].__getitem__, data['snapshot'])
    except ValueError as exc:
        raise DatasetError(str(exc)) from exc
    progress(out, 85, 'exporting', '正在生成排产汇总和批次回放')
    columns = ['制造单号', '批次', '优先级', '工艺路线', '工站', '设备', '工艺',
               '数量', '实际产能', '开始时间', '完成时间', '状态']
    schedule = pd.DataFrame(sorted(plan, key=lambda row: row[9]), columns=columns)
    schedule.insert(0, 'job_id', schedule['批次'])
    schedule['加工时间(分钟)'] = (schedule['完成时间'] - schedule['开始时间']).dt.total_seconds() / 60 if plan else []
    unscheduled = pd.DataFrame(columns=UNSCHEDULED_COLUMNS)
    initial_wip = pd.DataFrame(data['initial_wip'], columns=['machine', 'route', 'quantity', 'start_time', 'finish_time'])
    _write_summary_workbook(out, schedule, initial_wip, unscheduled)
    files = [dict(id='summary.xlsx', name='SOT-23-13R 排产汇总.xlsx', kind='xlsx')]
    result = shift_mes.dashboard(data)
    result.update(
        summaryWorkbookVersion=SUMMARY_WORKBOOK_VERSION,
        schedule=mes_schedule_records(schedule, ('开始时间', '完成时间')), files=files,
        batchFlow=shift_mes.replay(data, plan, 'SOT-23-13R 按班产能版 MES'),
        summary=dict(scheduled=int(schedule['批次'].nunique()), operations=len(schedule),
                     unscheduled=0, machinesUsed=int(schedule['设备'].nunique()),
                     duration=round(time.monotonic() - started, 2), strategy=STRATEGY_QUICK),
    )
    _write_result_archive(out, files)
    dump(out / 'result.json', result)


def run_order_mes(data, out, filename):
    started = time.monotonic()
    progress(out, 25, 'scheduling', '按订单拆批，沿六工站安排计划产能位')
    try:
        rows, batch_flow = order_mes.results(data, filename)
    except (ValueError, OverflowError) as exc:
        raise DatasetError(str(exc)) from exc
    progress(out, 85, 'exporting', '正在生成计划排程、订单交付和可视化结果')
    frame = pd.DataFrame(rows).sort_values('开始时间', kind='stable')
    plan = frame.drop(columns=['job_id']).rename(columns={'批次': '计划批号', '设备': '计划产能位',
                                                           '实际产能': '目标产能'})
    delivery = pd.DataFrame(batch_flow['orders'])
    for column in ('release', 'finish'):
        delivery[column] = pd.to_datetime(delivery[column], unit='ms', utc=True).dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    delivery.columns = ['制造单号', '产品代码', '计划数量', '计划批数', '发料时间', '交期日期', '预计完工', '逾期天数']
    with pd.ExcelWriter(out/'summary.xlsx', engine='openpyxl') as writer:
        plan.to_excel(writer, sheet_name='计划排程', index=False)
        delivery.to_excel(writer, sheet_name='订单交付', index=False)
        format_summary_workbook(writer.book)

    files = [dict(id='summary.xlsx', name='SOT-23-13R 订单排产方案.xlsx', kind='xlsx')]
    result = order_mes.dashboard(data)
    result.update(
        summaryWorkbookVersion=SUMMARY_WORKBOOK_VERSION, files=files, batchFlow=batch_flow,
        schedule=mes_schedule_records(frame, ('就绪时间', '开始时间', '完成时间')),
        summary=dict(scheduled=len(batch_flow['batches']), operations=len(rows), unscheduled=0,
                     machinesUsed=int(frame['设备'].nunique()), duration=round(time.monotonic()-started, 2),
                     strategy=STRATEGY_QUICK),
    )
    _write_result_archive(out, files)
    dump(out/'result.json', result)


def main():
    """解析命令行并执行数据校验或排产。"""
    cli = _argument_parser().parse_args()
    output_directory = Path(cli.output)
    output_directory.mkdir(parents=True, exist_ok=True)

    try:
        if cli.action == 'run':
            progress(
                output_directory,
                5,
                'loading',
                '正在读取生产数据与设备约束',
            )

        order_data = order_mes.load_order_mes(cli.dataset)
        if order_data is not None:
            if cli.action == 'validate':
                dump(output_directory/'metadata.json', order_mes.metadata(order_data))
                dump(output_directory/'dashboard.json', order_mes.dashboard(order_data))
            else:
                if cli.station or cli.strategy != STRATEGY_QUICK:
                    raise DatasetError('订单计划使用六工站连续排产，请选全部工站和快速生成。')
                run_order_mes(order_data, output_directory, 'SOT-23-13R MES 订单计划')
            return

        shift_data = shift_mes.load_shift_mes(cli.dataset)
        if shift_data is not None:
            if cli.action == 'validate':
                dump(output_directory / 'metadata.json', shift_mes.metadata(shift_data))
                dump(output_directory / 'dashboard.json', shift_mes.dashboard(shift_data))
            else:
                if cli.station or cli.strategy != STRATEGY_QUICK:
                    raise DatasetError('按班产能版 MES 使用六工站连续排产，请选全部工站和快速生成。')
                run_shift_mes(shift_data, output_directory)
            return

        data = load_product(cli.dataset)
        if cli.action == 'validate':
            dump(output_directory / 'metadata.json', metadata(data))
            dump(output_directory / 'dashboard.json', dashboard(data))
            return

        _enrich_source_from_metadata(data, cli.dataset) # 校验一下文件而已
        options = {'random_seed': cli.sa_seed}
        if cli.sa_iterations is not None:
            options.update(max_iterations=cli.sa_iterations, max_seconds=None)
        run(data, output_directory, cli.strategy, cli.station, options)
    except DatasetError as exc:
        dump(output_directory / 'error.json', {'message': str(exc)})
        raise


if __name__ == '__main__':
    main()
