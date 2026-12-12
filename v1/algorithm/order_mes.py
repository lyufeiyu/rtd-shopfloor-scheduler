"""将订单级 MES 工作簿接入工作台，沿用 LJW 的全流程排程。"""

from contextlib import closing
from datetime import datetime
from pathlib import Path
import sys

from openpyxl import load_workbook

from product_data import DatasetError, MAX_SHEET_ROWS, text
from provenance import file_sha256
from shift_mes import BEIJING, number

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ljw-algorithm'))
from schedule import LOT_SIZE, STATIONS, generate

FORMAT = 'sot23-order-mes'
FIELDS = {
    '订单': ('制造单号', '产品代码', '下单时间', '发料时间', '预期交货完成日期', '计划数量(只)'),
    '订单工站需求': ('制造单号', '工站', '工艺', '目标数量(只)'),
    '工站产能': ('工站', '设备或线数量'),
}


def required_rows(book, name):
    rows = book[name].values
    headers = [text(value) for value in next(rows, ())]
    fields = FIELDS[name]
    missing = [field for field in fields if headers.count(field) != 1]
    if missing:
        raise DatasetError(f'「{name}」缺少唯一表头：' + '、'.join(missing))
    indices = [headers.index(field) for field in fields]
    for index, row in enumerate(rows, 2):
        if index > MAX_SHEET_ROWS + 1:
            raise DatasetError(f'「{name}」最多支持 {MAX_SHEET_ROWS:,} 行。')
        if any(value is not None for value in row):
            yield {field: row[i] for field, i in zip(fields, indices)}


def load_order_mes(path):
    with Path(path).open('rb') as stream, closing(load_workbook(stream, read_only=True, data_only=True)) as book:
        if not {'订单工站需求', '工站产能'}.intersection(book.sheetnames):
            return None
        missing = [name for name in FIELDS if name not in book]
        if missing:
            raise DatasetError('订单计划缺少工作表：' + '、'.join(missing))
        try:
            orders, needs, slots = {}, {}, {}
            for row in required_rows(book, '订单'):
                key = text(row['制造单号'])
                if not key or key in orders or not text(row['产品代码']):
                    raise DatasetError(f'订单的制造单号或产品代码无效，或制造单号重复：{key}。')
                row['计划数量(只)'] = number(row['计划数量(只)'], '计划数量', positive=True, integer=True)
                row['产品代码'] = text(row['产品代码'])
                for field in ('下单时间', '发料时间', '预期交货完成日期'):
                    value = row[field]
                    if not isinstance(value, datetime):
                        value = datetime.fromisoformat(text(value))
                    row[field] = value.astimezone(BEIJING).replace(tzinfo=None) if value.tzinfo else value
                orders[key] = row

            for row in required_rows(book, '工站产能'):
                station = text(row['工站'])
                count = number(row['设备或线数量'], '设备或线数量', positive=True, integer=True)
                if slots.setdefault(station, count) != count:
                    raise DatasetError(f'{station} 的共享产能位数量不一致。')
            if not orders or set(slots) != set(STATIONS) or slots['TP'] != 1:
                raise DatasetError('订单计划需要非空订单和六个工站的产能。本版 TP 使用一条外协线。')

            for row in required_rows(book, '订单工站需求'):
                key = (text(row['制造单号']), text(row['工站']))
                process = text(row['工艺'])
                if key in needs or key[0] not in orders or key[1] not in slots or not process:
                    raise DatasetError(f'「订单工站需求」包含无效或重复的订单工站：{key[0]} / {key[1]}。')
                row['目标数量(只)'] = number(row['目标数量(只)'], '目标数量', positive=True)
                row['工艺'] = process
                needs[key] = row
            for order in orders:
                missing_steps = [station for station in STATIONS if (order, station) not in needs]
                if missing_steps:
                    raise DatasetError(f'订单 {order} 缺少工站需求：' + '、'.join(missing_steps))
            tp_limits = {needs[order, 'TP']['目标数量(只)'] for order in orders}
            if len(tp_limits) != 1:
                raise DatasetError('同一 TP 外协线的日额度必须一致。')
            tp_limit = next(iter(tp_limits))
            if any(min(LOT_SIZE, row['计划数量(只)']) > tp_limit for row in orders.values()):
                raise DatasetError('计划批数量超过 TP 日额度。')
        except (TypeError, ValueError) as exc:
            raise DatasetError(f'订单计划数据无效：{exc}') from exc

        sheets = [{'name': sheet.title, 'rows': max(0, (sheet.max_row or 0) - 1)} for sheet in book]
    return {'inputs': (orders, needs, slots), 'sheets': sheets, 'source': {'sha256': file_sha256(path)}}


def metadata(data):
    orders, _, slots = data['inputs']
    start = min(max(o['下单时间'], o['发料时间']) for o in orders.values())
    batches = sum((o['计划数量(只)'] + LOT_SIZE - 1) // LOT_SIZE for o in orders.values())
    return dict(format=FORMAT, snapshot=start.isoformat(), source=data['source'], sheets=data['sheets'],
                stations=list(STATIONS), warnings=[], counts=dict(machines=sum(slots.values()), pending=batches,
                                                                  orders=len(orders), wip=0),
                formatCheck=dict(status='passed', checkedSheets=len(data['sheets']), warningCount=0,
                                 requiredSheets=list(FIELDS)))


def dashboard(data):
    _, needs, slots = data['inputs']
    meta = metadata(data)
    machines = []
    for station in STATIONS:
        capacities = {row['工艺']: row['目标数量(只)'] for (_, step), row in needs.items() if step == station}
        machines.extend(dict(id=f'{station}-{slot:02}', stations=[station], route='', status='计划产能位', uph=None,
                             capacities=capacities, ready=meta['snapshot'], wipCount=0, downtimes=[])
                        for slot in range(1, slots[station] + 1))
    return dict(**meta, machines=machines, jobs=[], wip=[], initialWip=[], schedule=[], unscheduled=[])


def results(data, filename):
    orders, batches, finish, plan = generate(data['inputs'])

    def milliseconds(value):
        return round(value.replace(tzinfo=BEIJING).timestamp() * 1000)

    by_batch = {lot: dict(id=lot, order=order, quantity=qty, route='SOT-23-13R', steps=[])
                for lot, (order, qty) in batches.items()}
    order_batches = {order: [] for order in orders}
    for lot, (order, _) in batches.items():
        order_batches[order].append(lot)

    rows = []
    for order, lot, product, station, process, slot, qty, target, ready, start, end in plan:
        by_batch[lot]['steps'].append(dict(station=station, machine=slot, process=process,
                                            ready=milliseconds(ready), start=milliseconds(start),
                                            end=milliseconds(end), wip=False))
        rows.append({'job_id': lot, '制造单号': order, '批次': lot, '产品代码': product,
                     '工艺路线': 'SOT-23-13R', '工站': station, '设备': slot, '工艺': process,
                     '数量': qty, '实际产能': target, '就绪时间': ready, '开始时间': start,
                     '完成时间': end, '状态': '计划', '加工时间(分钟)': (end-start).total_seconds()/60})
    delivery = []
    for order, row in orders.items():
        lots = order_batches[order]
        due = row['预期交货完成日期'].date()
        complete = max(finish[lot] for lot in lots)
        delivery.append(dict(order=order, product=row['产品代码'], quantity=row['计划数量(只)'],
                             batches=len(lots), release=milliseconds(row['发料时间']), due=due.isoformat(),
                             finish=milliseconds(complete), lateDays=max(0, (complete.date()-due).days)))
    start = datetime.fromisoformat(metadata(data)['snapshot'])
    return rows, dict(workbook=filename, mode='order-plan', snapshot=milliseconds(start),
                      stations=list(STATIONS), batches=list(by_batch.values()), orders=delivery)
