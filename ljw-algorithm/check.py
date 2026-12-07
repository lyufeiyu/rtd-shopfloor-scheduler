"""独立检查导出的计划；不参与派工。Excel 时间读回后精确到毫秒。"""
from collections import defaultdict
from openpyxl import load_workbook
from schedule import MES, RESULT, STATIONS, DAY, SHIFT, records

src = load_workbook(MES, read_only=True, data_only=True)
orders = {r['制造单号']: r for r in records(src, '订单')}
demand = {(r['制造单号'], r['工站']): r for r in records(src, '订单工站需求')}
slots = {r['工站']: r['设备或线数量'] for r in records(src, '工站产能')}
src.close()

out = load_workbook(RESULT, read_only=True, data_only=True)
plan = records(out, '计划排程')
summary = records(out, '订单交付')
out.close()

lots = defaultdict(list)
intervals = defaultdict(list)
shipped = defaultdict(int)
quantities = defaultdict(int)
for task in plan:
    order, station = task['制造单号'], task['工站']
    slot, qty = task['计划产能位'], task['数量']
    start, end = task['开始时间'], task['完成时间']
    target = demand[order, station]['目标数量(只)']
    assert task['产品代码'] == orders[order]['产品代码']
    assert task['工艺'] == demand[order, station]['工艺'] and task['目标产能'] == target
    assert slot in {f'{station}-{i:02}' for i in range(1, slots[station] + 1)}
    assert qty > 0 and start >= task['就绪时间']
    if station == 'TP':
        shipped[slot, start.date()] += qty
        assert shipped[slot, start.date()] <= target
        duration = DAY
    else:
        intervals[slot].append((start, end))
        duration = SHIFT * (qty / target)
    assert abs((end - start - duration).total_seconds()) < 0.002
    lots[order, task['计划批号']].append(task)
    quantities[order, station] += qty

# 同一设备的时间段不能重叠；同一计划批必须按六站依次移交。
for periods in intervals.values():
    periods.sort()
    assert all(end <= start for (_, end), (start, _) in zip(periods, periods[1:]))
finish = defaultdict(list)
for (order, lot), tasks in lots.items():
    assert tuple(r['工站'] for r in tasks) == STATIONS
    assert len({r['数量'] for r in tasks}) == 1
    assert tasks[0]['就绪时间'] == max(orders[order]['下单时间'], orders[order]['发料时间'])
    assert all(a['完成时间'] == b['就绪时间'] for a, b in zip(tasks, tasks[1:]))
    finish[order].append(tasks[-1]['完成时间'])

# 各站数量分别对回原单，最后一批完工日决定整单是否逾期。
assert {r['制造单号'] for r in summary} == set(orders)
for row in summary:
    order = row['制造单号']
    assert all(quantities[order, s] == orders[order]['计划数量(只)'] for s in STATIONS)
    assert row['计划批数'] == len(finish[order])
    assert row['预计完工'] == max(finish[order])
    late_days = (row['预计完工'].date() - orders[order]['预期交货完成日期'].date()).days
    assert row['逾期天数'] == max(0, late_days)
late_orders = sum(r['逾期天数'] > 0 for r in summary)
print(f'通过：{len(orders)} 单，{len(lots)} 计划批，{len(plan)} 道任务；预计逾期 {late_orders} 单。')
