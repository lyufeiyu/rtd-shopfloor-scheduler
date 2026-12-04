"""SOT-23-13R：按目标班产能逐站排产。"""
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook

HERE = Path(__file__).resolve().parent
MES = HERE / 'SOT-23-13R_模拟MES_按班产能版.xlsx'
STATIONS = ('DB', 'WB', 'MD', 'TP', 'CP', 'TS')
DAY = timedelta(days=1)
SHIFT = timedelta(hours=12)


def schedule(book, snapshot):
    return schedule_rows(lambda sheet: list(book[sheet].values)[1:], snapshot)


def tp_daily_limits(device_rows):
    limits = {}
    for machine, _, _, station, _, target in device_rows:
        if station == 'TP' and limits.setdefault(machine, target) != target:
            raise ValueError(f'外协线 {machine} 的日额度不一致，请为同一条线填写统一的实际产能。')
    return limits


def schedule_rows(rows, snapshot):
    # 一台设备可以有多个工艺产能，但只共享一个可用时刻。
    capacity, free = {}, {}
    device_rows = rows('3-设备表')
    tp_limits = tp_daily_limits(device_rows)
    for machine, _, status, station, process, target in device_rows:
        capacity[machine, process] = target
        if status in ('空闲', '生产'):
            free[machine] = snapshot

    options = defaultdict(list)
    for route, station, machine, process in rows('5-工艺路线-设备表'):
        if machine in free:
            options[route, station].append((machine, process))

    priority = dict(rows('7-优先级'))
    queue = defaultdict(dict)  # 工站 → {批次: 最早就绪时间}
    lots = {}
    for order, lot, qty, route, _, station in rows('8-制造单批次流转表'):
        if route.startswith('SOT-23-13R') and station != 'OUTGOING':
            lots[lot] = order, qty, route
            queue[station][lot] = snapshot

    plan = []
    sent = defaultdict(int)  # TP 每条线、每个发出日已占用的数量

    def record(lot, station, machine, process, start, end, state):
        order, qty, route = lots[lot]
        plan.append((order, lot, priority[order], route, station, machine, process,
                     qty, capacity[machine, process], start, end, state))
        step = STATIONS.index(station)
        if step + 1 < len(STATIONS):
            queue[STATIONS[step + 1]][lot] = end

    # 在制任务保留设备和开工时间，只把预计完成后的任务交给下站。
    for _, lot, machine, station, route, start, qty in rows('6-WIP在制表'):
        if lot not in lots:
            continue
        del queue[station][lot]
        process = next(p for m, p in options[route, station] if m == machine)
        if station == 'TP':
            key = (machine, start.date())
            sent[key] += qty
            if sent[key] > tp_limits[machine]:
                raise ValueError(f'外协线 {machine} 在 {start.date()} 的已发出数量超过日额度。')
            end = max(snapshot, start + DAY)
        else:
            end = max(snapshot, start + SHIFT * (qty / capacity[machine, process]))
            free[machine] = end
        record(lot, station, machine, process, start, end, '在制')

    for station in STATIONS:
        pending = queue[station]
        while pending:
            choices = []
            for lot, ready in pending.items():
                order, qty, route = lots[lot]
                for machine, process in options[route, station]:
                    target = capacity[machine, process]
                    start = max(ready, free[machine])
                    if station == 'TP':
                        limit = tp_limits[machine]
                        if qty > limit:
                            continue
                        while sent[machine, start.date()] + qty > limit:
                            start = datetime.combine(start.date() + DAY, datetime.min.time())
                        end = start + DAY
                    else:
                        end = start + SHIFT * (qty / target)
                    # 先用最早可开工的机会；已就绪任务按优先级、就绪时间排序。
                    choices.append((start, -priority[order], ready, lot, end, machine, process))
            if not choices:
                raise ValueError(f'{station} 没有可用的设备或外协额度。')
            start, _, _, lot, end, machine, process = min(choices)
            del pending[lot]
            if station == 'TP':
                sent[machine, start.date()] += lots[lot][1]
            else:
                free[machine] = end
            record(lot, station, machine, process, start, end, '计划')
    return plan


if __name__ == '__main__':
    book = load_workbook(MES, read_only=True, data_only=True)
    snapshot = datetime.fromisoformat(book['数据概览']['A1'].value.split('｜')[-1])
    plan = schedule(book, snapshot)
    result = Workbook()
    sheet = result.active
    sheet.title = '排程'
    sheet.append('制造单号 批次 优先级 工艺路线 工站 设备 工艺 数量 实际产能 开始时间 完成时间 状态'.split())
    for row in sorted(plan, key=lambda r: r[9]):
        sheet.append(row)
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for col in 'ABCDEFGHIJKL':
        sheet.column_dimensions[col].width = 26 if col in 'DJK' else 17
    output = HERE / '排产结果.xlsx'
    result.save(output)
    print(f'{len(plan)} 条工站任务 → {output}')
