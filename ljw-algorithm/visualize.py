from collections import defaultdict
from html import escape
import json
from pathlib import Path
from openpyxl import load_workbook
from schedule import RESULT, STATIONS, records

here = Path(__file__).resolve().parent
book = load_workbook(RESULT, read_only=True, data_only=True)
lots = defaultdict(list)
release = {}
for r in records(book, '计划排程'):
    lot = r['计划批号']
    if r['工站'] == 'DB': release[lot] = r['就绪时间']
    lots[lot].append((r['工站'], r['计划产能位'], r['开始时间'], r['完成时间']))
book.close()

# 每个批次画一条真实路径；横轴始终是同一把时间尺。
def diagram(tasks, origin):
    start = origin
    finish = tasks[-1][3]
    minutes = lambda t: (t - start).total_seconds() / 60
    duration = minutes(finish)
    xpos = lambda t: 105 + 925 * minutes(t) / duration
    svg = ['<svg viewBox="0 0 1080 356" role="img" aria-label="六个工站的批次时间车道">']
    for j in range(5):
        t = start + (finish-start)*j/4; x = xpos(t)
        svg.append(f'<text x="{x}" y="19" text-anchor="middle">{t:%m-%d %H:%M}</text><path class="grid" d="M{x} 29v322"/>')
    previous = None
    for j, (station, machine, a, b) in enumerate(tasks):
        y = 56 + 54*j
        svg.append(f'<text x="10" y="{y+4}">{j+1:02}　{station}</text><path class="lane" d="M105 {y}H1030"/>')
        left, right = xpos(a), xpos(b)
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
routes = {}
options = []
for lot, tasks in lots.items():
    tasks.sort(key=lambda a: STATIONS.index(a[0]))
    svg,start,duration = diagram(tasks, release[lot])
    steps = [[s,m,(a-start).total_seconds()/60,(b-start).total_seconds()/60] for s,m,a,b in tasks]
    table = ''.join(f'<tr><td>{s}</td><td>{m}</td><td>{a:%m-%d %H:%M:%S}</td><td>{b:%m-%d %H:%M:%S}</td></tr>' for s,m,a,b in tasks)
    routes[lot] = dict(svg=svg, start=start.isoformat(), duration=duration, steps=steps, table=table)
    options.append(f'<option>{escape(lot)}</option>')
first = next(iter(routes.values()))
page = r'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>批次换道回放</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f3ed;color:#193c38;font:16px system-ui}main{max-width:1160px;margin:auto;padding:32px 22px}small{letter-spacing:.1em;color:#516d65}h1{margin:8px 0;font-size:36px}p{line-height:1.6}.panel{background:#fff;border:1px solid #cdd6ce;padding:16px;border-radius:10px;margin-top:14px}.controls{display:flex;align-items:center;gap:14px;flex-wrap:wrap}select,button{font:inherit;padding:7px;border-radius:5px}button{background:#195c50;color:white;border:0;padding:9px 16px;cursor:pointer}input{accent-color:#195c50;flex:1}#chart{overflow:auto}svg{display:block;width:100%;min-width:710px}svg text{font:12px system-ui;fill:#264841}.grid{stroke:#dce3dc;stroke-dasharray:3 4}.lane{stroke:#e8ebe6;stroke-width:9}.transfer{stroke:#ab8854;stroke-width:3;fill:none;stroke-dasharray:4 3}.work{stroke:#267867;stroke-width:9;stroke-linecap:round}#marker{visibility:hidden}td,th{text-align:left;padding:6px 12px;border-bottom:1px solid #e2e6df}table{border-collapse:collapse;font-size:14px}#status{font-variant-numeric:tabular-nums}</style>
<main><small>生产调度　/　SOT-23-13R</small><h1>计划批六站流转</h1><p>从上往下是工站顺序，从左往右是真实排程时间。每站只展开这批货选中的计划产能位，不把未使用的平行设备画进来。</p><div class="panel controls"><label>跟踪计划批　<select id="lot">__OPTIONS__</select></label><button id="play" disabled>▶ 播放</button><input id="time" disabled type="range" min="0" value="0" step="any" aria-label="批次回放时间"></div><p id="status">静态路线已显示。如播放按钮不可用，请用浏览器打开本地 HTML。</p><div class="panel" id="chart">__CHART__</div><p>绿色实线：设备占用（TP 为外协周转）　·　虚线向下：换到下一工站　·　虚线向右：等待开工</p><table><thead><tr><th>工站</th><th>计划产能位</th><th>进站 / 发出</th><th>完工 / 回厂</th></tr></thead><tbody id="rows">__ROWS__</tbody></table></main>
<script type="application/json" id="data">__DATA__</script><script>
const records=JSON.parse(document.getElementById('data').textContent);
const el=id=>document.getElementById(id), slider=el('time'), play=el('play');
const stations=['DB','WB','MD','TP','CP','TS']; let route,timer;
function draw(){
 const minute=Number(slider.value),step=route.steps.find(s=>minute<s[3]);
 const current=step||route.steps[route.steps.length-1];
 const state=!step?'已完成':minute<step[2]?'等候进站':step[0]==='TP'?'外协途中':'加工中';
 const marker=el('marker');marker.style.visibility='visible';
 marker.setAttribute('transform',`translate(${105+925*minute/route.duration} ${56+54*stations.indexOf(current[0])})`);
 const clock=new Date(Date.parse(route.start+'Z')+minute*60000).toISOString().slice(5,19).replace('T',' ');
 el('status').textContent=`${clock}　｜　${current[0]} → ${current[1]}　｜　${state}`;
}
function pause(){clearInterval(timer);timer=null;play.textContent='▶ 播放'}
function select(){pause();route=records[el('lot').value];slider.max=route.duration;slider.value=0;el('chart').innerHTML=route.svg;el('rows').innerHTML=route.table;draw()}
play.onclick=()=>{if(timer){pause();return}if(+slider.value>=route.duration)slider.value=0;play.textContent='Ⅱ 暂停';timer=setInterval(()=>{slider.value=Math.min(route.duration,+slider.value+route.duration/300);draw();if(+slider.value>=route.duration)pause()},100)};
el('lot').onchange=select;slider.oninput=draw;select();play.disabled=false;slider.disabled=false;
</script></html>
'''
for key,value in [('OPTIONS',''.join(options)),('CHART',first['svg']),('ROWS',first['table']),('DATA',json.dumps(routes,ensure_ascii=False).replace('<',r'\u003c'))]:
    page = page.replace('__'+key+'__',value)
(here/'真实订单排程回放.html').write_text(page,encoding='utf-8')

