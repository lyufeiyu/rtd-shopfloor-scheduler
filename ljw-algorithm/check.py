"""独立核对导出的排程，不参与派工。先运行 schedule.py。"""
from collections import defaultdict
from openpyxl import load_workbook
from schedule import MES, HERE, STATIONS, DAY

mes = load_workbook(MES, read_only=True, data_only=True)
result = load_workbook(HERE / '排产结果.xlsx', read_only=True)
by_lot, busy, daily = defaultdict(list), defaultdict(list), defaultdict(int)
allowed = set(list(mes['5-工艺路线-设备表'].values)[1:])
wip = set()
for order, lot, _, route, station, machine, process, qty, cap, start, end, state in list(result.active.values)[1:]:
    assert (route, station, machine, process) in allowed
    by_lot[lot].append((station, start, end))
    if state == '在制':
        wip.add((lot, machine, start))
    if station == 'TP':
        daily[machine, start.date()] += qty
        assert daily[machine, start.date()] <= cap and end >= start + DAY
    else:
        busy[machine].append((start, end))

for intervals in busy.values():
    intervals.sort()
    assert all(a[1] <= b[0] for a, b in zip(intervals, intervals[1:]))
for _, lot, _, _, _, station in list(mes['8-制造单批次流转表'].values)[1:]:
    tasks = by_lot[lot]
    expected = () if station == 'OUTGOING' else STATIONS[STATIONS.index(station):]
    assert tuple(t[0] for t in tasks) == expected
    assert all(a[2] <= b[1] for a, b in zip(tasks, tasks[1:]))
assert wip == {(r[1], r[2], r[5]) for r in list(mes['6-WIP在制表'].values)[1:]}
print('OK: 路线、设备资格、无重叠、在制保留、TP 日限额及回厂间隔')
