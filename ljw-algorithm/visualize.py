from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
import json
from pathlib import Path
from openpyxl import load_workbook
from schedule import MES, STATIONS

here = Path(__file__).resolve().parent
mes = load_workbook(MES, read_only=True, data_only=True)
origin = datetime.fromisoformat(mes['数据概览']['A1'].value.split('｜')[-1])
mes.close()
book = load_workbook(here / '排产结果.xlsx', read_only=True, data_only=True)
lots = defaultdict(list)
for _, lot, _, _, station, machine, _, qty, _, start, end, _ in list(book['排程'].values)[1:]:
    lots[lot].append((station, machine, start, end))
book.close()

# 每个批次画一条真实路径；横轴始终是同一把时间尺。
def diagram(tasks):
    start = min(origin, tasks[0][2]); finish = tasks[-1][3]
    minutes = lambda t: (t - start).total_seconds() / 60
    duration = max(1, minutes(finish))
    xpos = lambda t: 105 + 925 * minutes(t) / duration
    svg = ['<svg viewBox="0 0 1080 356" role="img" aria-label="六个工站的批次时间车道">']
    for j in range(5):
        t = start + (finish-start)*j/4; x = xpos(t)
        svg.append(f'<text x="{x}" y="19" text-anchor="middle">{t:%m-%d %H:%M}</text><path class="grid" d="M{x} 29v322"/>')
    previous = None
    for j, station in enumerate(STATIONS):
        y = 56 + 54*j
        svg.append(f'<text x="10" y="{y+4}">{j+1:02}　{station}</text><path class="lane" d="M105 {y}H1030"/>')
        task = next((a for a in tasks if a[0]==station), None)
        if not task: continue
        _, machine, a, b = task; left, right = xpos(a), xpos(b)
        if previous:
            px, py = previous
            svg.append(f'<path class="transfer" d="M{px} {py}V{y}H{left}"/>')
        elif a > start:
            svg.append(f'<path class="transfer" d="M105 {y}H{left}"/>')
        svg.append(f'<path class="work" d="M{left} {y}H{right}"><title>{machine}：{a:%m-%d %H:%M} → {b:%m-%d %H:%M}</title></path><text x="{min(left,975)}" y="{y-12}">{machine}</text>')
        previous = right,y
    svg.append('<g id="marker"><rect x="-11" y="-7" width="22" height="14" rx="4" fill="#ed9c32" stroke="#402c18"/><path d="M3 -4v8" stroke="#402c18"/></g></svg>')
    return ''.join(svg),start,duration

# 首屏直接写进 HTML，即使预览器禁用脚本也能看到路线和时间。
records = {}; options = []
for lot, tasks in sorted(lots.items(), key=lambda item:-len(item[1])):
    tasks.sort(key=lambda a: STATIONS.index(a[0]))
    svg,start,duration = diagram(tasks)
    steps = [[s,m,(a-start).total_seconds()/60,(b-start).total_seconds()/60] for s,m,a,b in tasks]
    table = ''.join(f'<tr><td>{s}</td><td>{m}</td><td>{a:%m-%d %H:%M:%S}</td><td>{b:%m-%d %H:%M:%S}</td></tr>' for s,m,a,b in tasks)
    records[lot] = dict(svg=svg, start=start.isoformat(), duration=duration, steps=steps, table=table)
    options.append(f'<option>{escape(lot)}</option>')
first = next(iter(records.values()))
page = (here/'road.html').read_text(encoding='utf-8')
for key,value in [('OPTIONS',''.join(options)),('CHART',first['svg']),('ROWS',first['table']),('DATA',json.dumps(records,ensure_ascii=False).replace('<',r'\u003c'))]:
    page = page.replace('__'+key+'__',value)
(here/'设备排程.html').write_text(page,encoding='utf-8')

