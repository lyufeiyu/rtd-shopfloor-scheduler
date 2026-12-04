"""上传版 SOT-23-13R 模拟 MES 工作簿与 RTD 的数据接口。"""

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path
import sys

from openpyxl import load_workbook

from product_data import DatasetError, MAX_SHEET_ROWS, text
from provenance import file_sha256

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ljw-algorithm'))
from schedule import DAY, SHIFT, STATIONS, schedule_rows, tp_daily_limits

FORMAT = 'sot23-shift-mes'
OVERVIEW = '数据概览'
DEVICE = '3-设备表'
ROUTE = '5-工艺路线-设备表'
WIP = '6-WIP在制表'
PRIORITY = '7-优先级'
LOTS = '8-制造单批次流转表'
HEADERS = {
    DEVICE: ('设备名', '设备产能UPH', '设备状态', '工站', '工艺', '实际产能'),
    ROUTE: ('工艺路线', '工站', '设备', '工艺'),
    WIP: ('制造单号', '批次', '设备', '工站', '工艺路线', '投产时间', '数量'),
    PRIORITY: ('制造单号', '优先级'),
    LOTS: ('制造单号', '批次', '数量', '工艺路线', '已完成工站', '下一工站'),
}
STATUS = {'生产': '生产中', '生产中': '生产中', '空闲': '空闲'}
BEIJING = timezone(timedelta(hours=8))


def read_rows(book, sheet, fields):
    """按字段名读取，统一成逐站算法所需的列序。"""
    rows = book[sheet].values
    header = [text(value) for value in next(rows, ())]
    for field in fields:
        if header.count(field) != 1:
            raise DatasetError(f'「{sheet}」需要唯一的「{field}」表头。')
    columns = [header.index(field) for field in fields]
    for index, row in enumerate(rows, 2):
        if index > MAX_SHEET_ROWS + 1:
            raise DatasetError(f'「{sheet}」最多支持 {MAX_SHEET_ROWS:,} 行。')
        if any(value is not None for value in row):
            yield index, tuple(row[i] for i in columns)


def datetime_value(value):
    moment = datetime.fromisoformat(text(value).replace('/', '-'))
    if moment.tzinfo is not None:
        moment = moment.astimezone(BEIJING).replace(tzinfo=None)
    return moment


def number(value, field, *, positive=False, integer=False):
    try:
        result = float(value)
    except (ValueError, TypeError):
        raise ValueError(f'「{field}」必须是数字。') from None
    if not math.isfinite(result) or (positive and result <= 0) or (integer and not result.is_integer()):
        description = '正整数' if integer else '正数' if positive else '有限数字'
        raise ValueError(f'「{field}」必须是{description}。')
    return int(result) if integer else result


def load_shift_mes(path):
    """识别并校验按班产能版格式。旧工作簿交还给原读取流程。"""
    with Path(path).open('rb') as stream, closing(load_workbook(stream, read_only=True, data_only=True)) as book:
        title = text(book[OVERVIEW]['A1'].value) if OVERVIEW in book else ''
        device_header = next(book[DEVICE].values, ()) if DEVICE in book else ()
        if not title.startswith('SOT-23-13R') and not {'工站', '工艺', '实际产能'}.issubset(device_header):
            return None
        missing = [sheet for sheet in (OVERVIEW, *HEADERS) if sheet not in book]
        if missing:
            raise DatasetError('按班产能版 MES 缺少工作表：' + '、'.join(missing))
        try:
            snapshot = datetime_value(title.rsplit('｜', 1)[1])
        except (ValueError, IndexError):
            raise DatasetError('「数据概览」A1 应为「SOT-23-13R 模拟 MES 快照｜YYYY-MM-DD HH:MM:SS」。') from None

        raw = {sheet: list(read_rows(book, sheet, fields)) for sheet, fields in HEADERS.items()}
        sheets = [{'name': sheet, 'rows': len(raw[sheet]) if sheet in raw else max(0, (book[sheet].max_row or 0) - 1)}
                  for sheet in book.sheetnames]
    try:
        data = normalize(raw, snapshot)
    except DatasetError:
        raise
    except (ValueError, OverflowError) as exc:
        raise DatasetError(str(exc)) from exc
    data['sheets'] = sheets
    data['source'] = {'sha256': file_sha256(path)}
    return data


def normalize(raw, snapshot):
    machines, capacity = {}, {}
    rows = {sheet: [] for sheet in HEADERS}
    for index, (machine, uph, status, station, process, target) in raw[DEVICE]:
        machine, status, station, process = map(text, (machine, status, station, process))
        if not machine or not process or not status or station not in STATIONS or (machine, process) in capacity:
            raise ValueError(f'「{DEVICE}」第 {index} 行的设备、状态、工站或工艺无效或重复。')
        target = number(target, '实际产能', positive=True)
        uph = None if uph is None and station == 'TP' else number(uph, '设备产能UPH', positive=True)
        item = machines.setdefault(machine, dict(id=machine, uph=uph, status=STATUS.get(status, status),
                                                stations=[station], route='', ready=snapshot.isoformat(),
                                                wipCount=0, downtimes=[], capacities={}))
        if item['stations'] != [station] or item['status'] != STATUS.get(status, status):
            raise ValueError(f'「{DEVICE}」设备 {machine} 的工站或状态不一致。')
        item['capacities'][process] = target
        capacity[machine, process] = target
        normalized_status = '生产' if status == '生产中' else status
        rows[DEVICE].append((machine, uph, normalized_status, station, process, target))
    tp_limits = tp_daily_limits(rows[DEVICE])

    options = defaultdict(list)
    for index, raw_route in raw[ROUTE]:
        route, station, machine, process = map(text, raw_route)
        if (not route or (machine, process) not in capacity or station not in machines[machine]['stations']):
            raise ValueError(f'「{ROUTE}」第 {index} 行的设备、工站或工艺没有有效的实际产能。')
        rows[ROUTE].append((route, station, machine, process))
        if machines[machine]['status'] in STATUS.values():
            options[route, station].append((machine, process))

    priorities = {}
    for index, (order, priority) in raw[PRIORITY]:
        order = text(order)
        if not order or order in priorities:
            raise ValueError(f'「{PRIORITY}」第 {index} 行的制造单号为空或重复。')
        priorities[order] = number(priority, '优先级')
    rows[PRIORITY] = list(priorities.items())

    lots = {}
    for index, (order, lot, qty, route, previous, station) in raw[LOTS]:
        order, lot, route, previous, station = map(text, (order, lot, route, previous, station))
        if not order or not lot or lot in lots or not route.startswith('SOT-23-13R'):
            raise ValueError(f'「{LOTS}」第 {index} 行的制造单、批次或 SOT-23-13R 工艺路线无效，或批次重复。')
        if station not in (*STATIONS, 'OUTGOING'):
            raise ValueError(f'批次 {lot} 的下一工站 {station or "为空"}不符合六工站路线。')
        qty = number(qty, '数量', positive=True, integer=True)
        if station != 'OUTGOING':
            if order not in priorities:
                raise ValueError(f'制造单 {order} 缺少优先级。')
            for step in STATIONS[STATIONS.index(station):]:
                if not options[route, step]:
                    raise ValueError(f'工艺路线 {route} 在 {step} 没有可用设备。')
                if step == 'TP' and all(qty > tp_limits[m] for m, _ in options[route, step]):
                    raise ValueError(f'批次 {lot} 超过 TP 单日额度，需先拆批。')
        lots[lot] = dict(id=lot, order=order, quantity=qty, route=route, station=station)
        rows[LOTS].append((order, lot, qty, route, previous, station))
    if not lots:
        raise ValueError(f'「{LOTS}」没有批次记录。')

    occupied, wip, initial_wip = set(), {}, []
    sent = defaultdict(int)
    for index, (order, lot, machine, station, route, start, qty) in raw[WIP]:
        order, lot, machine, station, route = map(text, (order, lot, machine, station, route))
        try:
            start = datetime_value(start)
        except ValueError:
            raise ValueError(f'「{WIP}」第 {index} 行的投产时间无效。') from None
        qty = number(qty, '数量', positive=True, integer=True)
        lot_data = lots.get(lot)
        process = next((p for m, p in options[route, station] if m == machine), None)
        if (not lot_data or lot in wip or not process or start > snapshot or
                (order, route, station, qty) != (lot_data['order'], lot_data['route'], lot_data['station'], lot_data['quantity'])):
            raise ValueError(f'「{WIP}」第 {index} 行在制记录与批次、设备资格或数据快照不一致。')
        target = capacity[machine, process]
        if station == 'TP':
            key = (machine, start.date())
            sent[key] += qty
            if sent[key] > tp_limits[machine]:
                raise ValueError(f'外协线 {machine} 在 {start.date()} 的已发出数量超过日额度。')
        else:
            if machine in occupied:
                raise ValueError(f'设备 {machine} 有多条同时在制记录。')
            occupied.add(machine)
        finish = max(snapshot, start + (DAY if station == 'TP' else SHIFT * (qty / target)))
        item = machines[machine]
        item.update(ready=max(item['ready'], finish.isoformat()), route=route, wipCount=item['wipCount'] + 1)
        rows[WIP].append((order, lot, machine, station, route, start, qty))
        wip[lot] = dict(zip(HEADERS[WIP], (order, lot, machine, station, route, start.isoformat(), qty)), job_id=lot)
        initial_wip.append(dict(machine=machine, route=route, quantity=qty, start_time=start.isoformat(), finish_time=finish.isoformat()))

    jobs = [
        dict(id=lot, station=b['station'], route=b['route'], quantity=b['quantity'],
             priority=priorities[b['order']], candidates=list(dict.fromkeys(m for m, _ in options[b['route'], b['station']])),
             excluded={})
        for lot, b in lots.items() if b['station'] != 'OUTGOING' and lot not in wip
    ]
    counts = dict(machines=len(machines), pending=len(jobs), wip=len(wip), completedExcluded=sum(b['station']=='OUTGOING' for b in lots.values()),
                  wipExcluded=len(wip))
    return dict(snapshot=snapshot, rows=rows, lots=lots, machines=list(machines.values()),
                wip=list(wip.values()), initial_wip=initial_wip, jobs=jobs, counts=counts)


def metadata(data):
    return dict(format=FORMAT, snapshot=data['snapshot'].isoformat(), counts=data['counts'],
                warnings=[], source=data['source'], stations=list(STATIONS), sheets=data['sheets'],
                formatCheck=dict(status='passed', checkedSheets=len(data['sheets']), warningCount=0,
                                 requiredSheets=[OVERVIEW, *HEADERS]))


def dashboard(data):
    return dict(**metadata(data), machines=data['machines'], jobs=data['jobs'], wip=data['wip'],
                initialWip=data['initial_wip'], schedule=[], unscheduled=[])


def replay(data, plan, filename):
    def milliseconds(value):
        return round(value.replace(tzinfo=BEIJING).timestamp() * 1000)

    batches = {lot: dict(id=lot, order=b['order'], quantity=b['quantity'], route=b['route'], steps=[])
               for lot, b in data['lots'].items()}
    for _, lot, _, _, station, machine, process, _, _, start, end, state in plan:
        batches[lot]['steps'].append(dict(station=station, machine=machine, process=process,
                                          start=milliseconds(start), end=milliseconds(end), wip=state=='在制'))

    def batch_order(batch):
        steps = batch['steps']
        return (-len(steps), steps[0]['start'] if steps else 0, batch['id'])

    return dict(workbook=filename, snapshot=milliseconds(data['snapshot']), stations=STATIONS,
                batches=sorted(batches.values(), key=batch_order))
