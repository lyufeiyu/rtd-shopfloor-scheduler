"""订单级有限产能计划。计划批和产能位均非现场 MES 编号。"""
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from openpyxl import Workbook, load_workbook

HERE = Path(__file__).resolve().parent
MES = HERE.parent / 'datas' / 'SOT-23-13R_MES真实数据.xlsx'
RESULT = HERE / '真实订单排产结果.xlsx'
LOT_SIZE = 100_000  # 计划拆批上限（只），不是现场实际批量
DAY = timedelta(days=1)
SHIFT = timedelta(hours=12)
STATIONS = ('DB', 'WB', 'MD', 'TP', 'CP', 'TS')


def records(book, sheet):
    rows = book[sheet].values
    names = next(rows)
    return [dict(zip(names, row)) for row in rows]


def read_inputs():
    book = load_workbook(MES, read_only=True, data_only=True)
    orders = {r['制造单号']: r for r in records(book, '订单')}
    needs = {(r['制造单号'], r['工站']): r for r in records(book, '订单工站需求')}
    slots = {r['工站']: r['设备或线数量'] for r in records(book, '工站产能')}
    book.close()
    return orders, needs, slots


def split_orders(orders):
    batches = {}  # 计划批号 → (制造单号, 数量)
    ready = {}
    for order, r in orders.items():
        total = r['计划数量(只)']
        for index, offset in enumerate(range(0, total, LOT_SIZE), 1):
            lot = f'{order}-P{index:03}'
            batches[lot] = order, min(LOT_SIZE, total - offset)
            ready[lot] = max(r['下单时间'], r['发料时间'])

    return batches, ready


def next_shipping_time(ready, qty, daily_limit, shipped):
    """TP 不锁机：当天发不下这批，就查下一个自然日。"""
    if qty > daily_limit:
        raise ValueError('整批超过 TP 日额度，需调小 LOT_SIZE')
    start = ready
    while shipped[start.date()] + qty > daily_limit:
        start = datetime.combine(start.date() + DAY, datetime.min.time())
    return start


def generate(inputs=None):
    orders, needs, slots = read_inputs() if inputs is None else inputs
    batches, ready = split_orders(orders)
    plan = []
    for station in STATIONS:
        free = {slot: min(ready.values()) for slot in range(1, slots[station] + 1)}
        shipped = defaultdict(int)  # 本封装 TP 为一条线
        pending = set(batches)
        while pending:
            first_free = min(free.values())

            def dispatch_key(lot):
                order, qty = batches[lot]
                if station == 'TP':
                    limit = needs[order, station]['目标数量(只)']
                    start = next_shipping_time(ready[lot], qty, limit, shipped)
                else:
                    start = max(ready[lot], first_free)
                return start, orders[order]['预期交货完成日期'], ready[lot], lot

            # 先选批，再分设备；同刻可开工时，先交期、再就绪时间、最后批号。
            start, _, _, lot = min(map(dispatch_key, pending))
            order, qty = batches[lot]
            demand = needs[order, station]
            process = demand['工艺']
            target = demand['目标数量(只)']
            if station == 'TP':
                slot = 1
                shipped[start.date()] += qty
                end = start + DAY
            else:
                slot = next(i for i in free if free[i] <= start)
                end = start + SHIFT * (qty / target)
                free[slot] = end
            plan.append((order, lot, orders[order]['产品代码'], station, process,
                         f'{station}-{slot:02}', qty, target, ready[lot], start, end))
            ready[lot] = end
            pending.remove(lot)
    return orders, batches, ready, plan


def export(orders, batches, finish, plan):
    book = Workbook()
    sheet = book.active
    sheet.title = '计划排程'
    sheet.append('制造单号 计划批号 产品代码 工站 工艺 计划产能位 数量 目标产能 就绪时间 开始时间 完成时间'.split())
    for row in plan:
        sheet.append(row)
    summary = book.create_sheet('订单交付')
    summary.append('制造单号 产品代码 计划数量 计划批数 发料时间 交期日期 预计完工 逾期天数'.split())
    for order, r in orders.items():
        lots = [lot for lot, (owner, _) in batches.items() if owner == order]
        end = max(finish[lot] for lot in lots)
        due = r['预期交货完成日期']
        summary.append((order,r['产品代码'],r['计划数量(只)'],len(lots),r['发料时间'],due,end,max(0,(end.date()-due.date()).days)))
    for sheet in book:
        sheet.freeze_panes = 'A2'
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            sheet.column_dimensions[cell.column_letter].width = 22
    book.save(RESULT)

if __name__ == '__main__':
    export(*generate())
    print(RESULT.name)
