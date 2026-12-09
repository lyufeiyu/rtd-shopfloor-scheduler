/* 前端仅调用业务接口，不读取、执行或展示算法源码与运行日志。 */
'use strict';
const $=s=>document.querySelector(s);
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=v=>Number(v||0).toLocaleString('zh-CN',{maximumFractionDigits:1});
const parse=v=>new Date(/[zZ]|[+-]\d\d:\d\d$/.test(String(v))?v:String(v).replace(' ','T')+'+08:00');
const date=v=>v?parse(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'—';
const labels={queued:'等待排产',running:'正在处理',succeeded:'已完成',failed:'未完成'};
const S={view:'workspace',datasets:[],dataset:null,data:null,jobs:[],job:null,result:null,strategy:'quick',station:'',filterStation:'',filterStatus:'',query:'',filterQuery:'',page:0,resultTab:'overview',uploadRecords:[],historyOpen:false,uploading:false,submitting:false,online:false,sortKey:'',sortDir:1,deviceSortKey:'',deviceSortDir:1,jobCollapsed:false,assistantOpen:false,tables:[],assembleSnapshot:'',tablesDefs:{},tablesActiveTab:'',tablesData:null,tablesPage:0,tablesSearch:'',tablesSortKey:'',tablesSortDir:1,tablesUploading:false,tablesMode:'unified'};
const PAGE=20;let pollTimer,heartbeatTimer,loadVersion=0,lastFocus;
async function api(url,options={}){const response=await fetch(url,{cache:'no-store',...options});let body;try{body=await response.json();}catch{throw Error('服务返回异常，请稍后重试。');}if(!response.ok)throw Error(body.error?.message||'操作未完成。');return body;}
function error(message){$('#banner').textContent=message;$('#banner').hidden=!message;}
function toast(message){$('#toast').textContent=message;$('#toast').hidden=false;clearTimeout(toast.timer);toast.timer=setTimeout(()=>$('#toast').hidden=true,3500);}
function showStorageWarnings(...responses){const warnings=responses.flatMap(response=>Array.isArray(response?.warnings)?response.warnings:[]);if(warnings.length)error(warnings.join(' '));return warnings.length>0;}
function statusClass(s){return ['生产中','running','succeeded'].includes(s)?'running':['故障','停机','不可用','数据冲突','failed'].includes(s)?'fault':['维修','维修中'].includes(s)?'maintenance':'idle';}
function badge(s){return `<span class="state ${statusClass(s)}">${esc(labels[s]||s)}</span>`;}
function currentRows(){let rows=S.resultTab==='unscheduled'?(S.result?.unscheduled||[]):(S.result?.schedule||[]);rows=rows.filter(r=>{if(S.filterStation&&(r['工站']||r['下一工站'])!==S.filterStation)return false;if(S.filterQuery){const q=S.filterQuery.toLowerCase();const fields=[r.job_id,r['设备'],r['工站'],r['下一工站'],r['工艺路线'],r['未排原因']].filter(Boolean);if(!fields.some(f=>String(f).toLowerCase().includes(q)))return false;}return true;});if(S.sortKey){const k=S.sortKey,d=S.sortDir;rows=[...rows].sort((a,b)=>{const va=a[k],vb=b[k];if(va==null&&vb==null)return 0;if(va==null)return 1;if(vb==null)return -1;if(typeof va==='number'&&typeof vb==='number')return (va-vb)*d;const sa=String(va),sb=String(vb);return sa.localeCompare(sb,'zh-CN')*d;});}return rows;}
function machineRows(){let rows=(S.data?.machines||[]).filter(m=>(!S.filterStation||m.stations.includes(S.filterStation))&&(!S.filterStatus||m.status===S.filterStatus)&&[m.id,m.route,...m.stations].join(' ').toLowerCase().includes(S.query.toLowerCase()));if(S.deviceSortKey){const k=S.deviceSortKey,d=S.deviceSortDir;rows=[...rows].sort((a,b)=>{const va=a[k],vb=b[k];if(va==null&&vb==null)return 0;if(va==null)return 1;if(vb==null)return -1;if(typeof va==='number'&&typeof vb==='number')return (va-vb)*d;const sa=String(va),sb=String(vb);return sa.localeCompare(sb,'zh-CN')*d;});}return rows;}
function stationOptions(value='',includeAll=true){return (includeAll?'<option value="">全部工站</option>':'')+((S.view==='results'?S.result?.stations:null)||S.dataset?.stations||[]).map(s=>`<option value="${esc(s)}" ${s===value?'selected':''}>${esc(s)}</option>`).join('');}
function formatCheck(d){const c=d?.formatCheck||{};const warning=Number(c.warningCount||d?.warnings?.length||0)>0;const status=c.status==='passed'&&!warning?'通过':'通过，含提示';return `<div class="format-check"><div><span class="check-icon ${warning?'warning':''}">${warning?'!':'✓'}</span><div><strong>数据集格式检查：${status}</strong><p>已检查 ${num(c.checkedSheets||d?.sheets?.length||0)} 张工作表和必需字段；${warning?`发现 ${num(c.warningCount||d.warnings.length)} 项数据提示，已在下方列出。`:'未发现格式或关键字段问题。'}</p></div></div></div>`;}
function noData(text='导入数据后，即可查看设备和生成排产方案。',action='导入数据集'){return `<div class="panel empty"><span class="empty-mark">—</span><h2>工作区等待就绪</h2><p>${text}</p><button class="primary" data-view="workspace">${action} ↗</button></div>`;}
const batchFlow=window.PackageFlow;
const overview=window.PackageOverview;
const isShiftMes=d=>d?.format==='sot23-shift-mes';
const isOrderMes=d=>d?.format==='sot23-order-mes';
const isContinuousMes=d=>isShiftMes(d)||isOrderMes(d);
let replayBatch='';
let tableRequest=0, tableListRequest=0;
const tablesReady=()=>Object.keys(S.tablesDefs).length>0&&Object.keys(S.tablesDefs).every(t=>S.tables.some(x=>x.type===t));
function updateCurrentTables(){
 const seen=new Set();
 S.tables=S.uploadRecords.filter(t=>{
   if(!S.tablesDefs[t.type]||(t.dataset_id&&t.dataset_id!==S.dataset?.id)||seen.has(t.type))return false;
   seen.add(t.type);
   return true;
 });
}
function snapshotField(){
 return `<label class="field-label" for="assemble-snapshot">排产快照（北京时间）</label>
   <input id="assemble-snapshot" type="datetime-local" step="1" value="${esc(S.assembleSnapshot)}" required>`;
}
function mountBatchFlow(board){
 if(batchFlow){batchFlow.mount(board,S.result?.batchFlow,replayBatch);replayBatch='';}
 else board.innerHTML='<div class="empty" role="status">批次流转资源加载失败，请刷新页面。如果问题持续，请重新启动 RTD 服务。</div>';
}
function mountOverview(board){
 if(overview)overview.mount(board,S.result,batch=>{
   replayBatch=batch;S.resultTab='flow';render();$('#flow-batch')?.focus();
 });
 else board.innerHTML='<div class="empty" role="status">总体排产方案资源加载失败，请刷新页面。如果问题持续，请重新启动 RTD 服务。</div>';
}
function render(){
 batchFlow?.stop();
 document.querySelectorAll('.nav').forEach(n=>n.classList.toggle('active',n.dataset.view===S.view));
 $('#title').textContent={workspace:'生产调度工作台',datatables:'生产数据导入与管理',devices:isOrderMes(S.dataset)?'计划产能位':'设备资源与生产负荷',results:'排产方案',history:'排产任务记录'}[S.view];
 $('#dataset-select').innerHTML=S.datasets.length?S.datasets.map(d=>`<option value="${d.id}" ${d.id===S.dataset?.id?'selected':''}>${esc(d.filename)}</option>`).join(''):'<option value="">尚未导入数据</option>';
 if (!S.dataset && S.datasets.length) {
   const placeholder = new Option('选择当前数据集…', '', true, true);
   placeholder.disabled = true;
   $('#dataset-select').prepend(placeholder);
   $('#dataset-select').value = '';
 }
 $('#dataset-select').disabled=S.uploading||S.submitting;
 $('#service-label').textContent=S.online?'服务已连接':'服务未连接';$('#service-dot').classList.toggle('online',S.online);
 const replaySource=S.result?.batchFlow?.workbook;
 $('#data-source').textContent=S.view==='results'&&replaySource?`方案数据 · ${replaySource}`:isOrderMes(S.dataset)?`计划起点 ${date(S.dataset.snapshot)} · 订单级 MES`:S.dataset?`数据快照 ${S.dataset.snapshot} · 状态来自导入数据，非实时采集`:'导入您的数据集，开始安排生产。';
 renderJob();
 $('#content').innerHTML=S.view==='workspace'?workspace():S.view==='datatables'?datatables():S.view==='devices'?devices():S.view==='results'?results():history();
 $('#assistant-shade').hidden=!S.assistantOpen;
 $('#assistant-toggle').classList.toggle('hidden',S.assistantOpen);
 const board=$('#package-flow');
 if(board)mountBatchFlow(board);
 const overviewBoard=$('#package-overview');
 if(overviewBoard)mountOverview(overviewBoard);
 bind();
 if(typeof renderAssistant==='function')renderAssistant();
}
function renderJob(){const j=S.job,host=$('#job-status');host.hidden=!j||(S.view==='results'&&j.status==='succeeded');if(host.hidden)return;
 const p=j.progress||{percent:j.status==='succeeded'?100:0,stage:j.status==='succeeded'?'done':j.status==='queued'?'queued':'loading',message:j.status==='succeeded'?'方案与下载文件已就绪':'等待任务更新'};
 const percent=Math.max(0,Math.min(100,Number(p.percent)||0));
 const stages=['queued','loading','scheduling','checking','exporting','done'];
 const collapsed=S.jobCollapsed;
 host.innerHTML=`<div class="job-status ${j.status}" role="status"><div class="job-heading"><button class="job-collapse-btn" id="job-collapse" aria-label="${collapsed?'展开':'折叠'}排产进度" title="${collapsed?'展开':'折叠'}排产进度">${collapsed?'▶':'▼'}</button><strong>${['queued','running'].includes(j.status)?'<span class="spinner"></span>':''}${labels[j.status]}</strong><span>任务 ${j.id.slice(0,8)} · ${percent}%</span></div>${collapsed?'':`<p>${esc(j.status==='failed'?j.error:p.message||'等待任务更新')} ${j.status==='running'?'您可继续浏览，完成后会通知您。':''}</p><progress max="100" value="${percent}" aria-label="排产阶段进度">${percent}%</progress><div class="progress-stages">${['排队','读取数据','工站排产','约束核验','生成文件','完成'].map((label,i)=>`<span class="${i<=stages.indexOf(p.stage)?'reached':''}">${label}</span>`).join('')}</div><div class="job-bottom"><span class="tiny">按已完成阶段与工站统计，非剩余时间估算。</span>${j.status==='succeeded'?`<div class="result-downloads"><button class="text-button" data-view="results">查看排产方案 →</button>${S.result?downloadLink('summary.xlsx','下载 Excel',true):''}</div>`:''}${j.status==='failed'?'<button class="text-button" data-view="workspace">返回工作台重新排产 →</button>':''}</div>`}</div>`;
}
function workspace(){const d=S.dataset,real=isOrderMes(d),shift=isContinuousMes(d)||!d,ready=tablesReady();
 return `<div class="intro-grid"><section class="upload-panel panel"><div class="upload-top"><span><span class="step-number">一</span>导入生产数据</span><span class="tiny">DATA INTAKE</span></div><h2>新的计划，从这里开始。</h2><p>上传订单级 MES，或导入包含设备和在制批次的数据。<br>文件通过格式检查后，才会出现任何生产统计。</p><label class="dropzone" id="dropzone" tabindex="0" role="button" aria-label="上传 Excel 数据集"><span class="upload-icon">↑</span><strong>${S.uploading?'正在上传并校验，请稍候…':'拖入 Excel 文件，或 <span class="browse">选择文件</span>'}</strong><small>仅支持 .xlsx · 最大 20 MB</small><input class="file-input" id="upload" type="file" accept=".xlsx" ${S.uploading?'disabled':''}></label><div class="upload-note"><span>原始文件保存在服务端</span><button class="text-button" data-upload-history>管理上传记录 →</button></div></section><section class="panel planning-panel"><div class="panel-heading"><h2><span class="step-number">二</span>安排本次生产</h2><span class="tiny">结果独立保存，可随时回看</span></div><div class="run-config">${shift?`<div><span class="field-label">排产范围</span><p>DB → WB → MD → TP → CP → TS</p></div><div><span class="field-label">排产方式</span><p>${real?'每 10 万只拆为一批，按工站产能和订单交期排产。':'按班产能连续排产，TP 按单日外协额度。'}</p></div>`:`<div><label class="field-label" for="run-station">排产范围</label><select id="run-station" ${!d&&!ready?'disabled':''}>${stationOptions(S.station)}</select><p class="hint">共用设备的已占用时段会在工站之间传递。</p></div><div><label class="field-label">方案偏好</label><div class="segmented"><button data-strategy="quick" class="${S.strategy==='quick'?'active':''}">快速生成</button><button data-strategy="balanced" class="${S.strategy==='balanced'?'active':''}">均衡优化</button></div><p class="hint">${S.strategy==='quick'?'优先处理紧急、可选设备较少的批次。':'在同优先级批次内调整顺序，综合减少等待与负荷差异。'}</p></div>`}<div>${!d&&ready?snapshotField():''}<button id="run" class="primary" ${!d&&!ready||S.uploading||S.submitting||['queued','running'].includes(S.job?.status)?'disabled':''}>${S.submitting?'正在提交…':'生成排产方案'} <span>→</span></button><p class="hint">仅生成生产计划，不直接控制现场设备。</p></div></div></section></div><section class="panel overview-panel"><div class="panel-heading"><h2><span class="step-number">三</span>数据概况</h2><span class="tiny">${d||ready?'已准备好':'等待上传'}</span></div>${d?`<div class="dataset-body"><div class="file-heading"><span class="file-icon">XLSX</span><div><strong>${esc(d.filename)}</strong><p>${real?'计划起点':'快照'} ${date(d.snapshot)} · ${(d.size/1024/1024).toFixed(2)} MB</p></div><span class="tag ${d.warnings.length?'caution':''}">${d.warnings.length?'含数据提示':'校验通过'}</span></div>${formatCheck(d)}<div class="stats"><div class="stat"><span>${real?'计划产能位':'设备资源'}</span><strong>${num(d.counts.machines)}<small>${real?'位':'台'}</small></strong></div><div class="stat"><span>待排批次</span><strong>${num(d.counts.pending)}<small>批</small></strong></div><div class="stat"><span>${real?'制造单':'在制记录'}</span><strong>${num(real?d.counts.orders:d.counts.wip)}<small>条</small></strong></div></div><p class="tiny">${real?'按订单下单与发料时间确定最早投产时刻。':shift?`已有 ${num(d.counts.completedExcluded)} 批到达出货站，${num(d.counts.wip)} 批沿用在制设备和开工时间。`:`已排除 ${num(d.counts.completedExcluded)} 条无下一工站记录，以及 ${num(d.counts.wipExcluded)} 条已在制批次。`}</p><details class="data-details"><summary>查看 ${d.sheets.length} 张数据表与 ${d.warnings.length} 项处理提示</summary><div class="sheet-table">${d.sheets.map(s=>`<div><span>${esc(s.name)}</span><span>${num(s.rows)} 行</span></div>`).join('')}</div><ul>${d.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}</ul></details></div>`:ready?`<div class="dataset-body"><div class="file-heading"><span class="file-icon">📋</span><div><strong>已导入 ${Object.keys(S.tablesDefs).length} 张数据表</strong><p>通过【数据导入】页面逐个上传</p></div><span class="tag">数据就绪</span></div></div>`:'<div class="empty"><span class="empty-mark">↗</span><h2>等待第一份生产数据</h2><p>上传并通过格式检查后，才会显示设备、批次和 WIP 统计。</p></div>'}</section><section class="policy"><div><strong>${real?'先确认订单和产能':'先确认可加工'}</strong><p>${real?'校验订单、工站产能和六道工站需求。':'校验工艺认证、设备状态和芯片要求，保留未排原因。'}</p></div><div><strong>${real?'按订单接续生产':'尊重已有生产'}</strong><p>${real?'前一工站完工后才可投下一站，TP 受单日外协额度约束。':'在制批次占用原设备，新增任务避让维修窗口与其他任务。'}</p></div><div><strong>保留每一份方案</strong><p>按次保存排产结果，可以查看历史记录并下载 Excel。</p></div></section>`;
}
function pagination(count){const total=Math.max(1,Math.ceil(count/PAGE));return `<div class="pagination"><span>共 ${num(count)} 条 · 第 ${S.page+1} / ${total} 页</span><div><button id="prev" ${!S.page?'disabled':''}>← 上一页</button><span class="page-jump"><input id="page-input" type="number" min="1" max="${total}" value="${S.page+1}" aria-label="跳转到页码" title="输入页码后按回车跳转"><span>/${total} 页</span></span><button id="next" ${(S.page+1)*PAGE>=count?'disabled':''}>下一页 →</button></div></div>`;}
function devices(){if(!S.data)return noData();const ms=machineRows();const all=S.data.machines;
 if(isOrderMes(S.dataset)){
   const scheduled=new Map();
   for(const row of S.result?.schedule||[])scheduled.set(row['设备'],(scheduled.get(row['设备'])||0)+1);
   const stations=S.dataset.stations;
   return `<section class="panel"><div class="panel-heading"><div><h2>计划产能位</h2><p class="tiny">根据 MES 各工站的设备或线数量生成，用于排程分配。</p></div></div><div class="table-wrap"><table>
   <thead><tr><th>工站</th><th>产能位</th><th>本方案工序</th></tr></thead><tbody>${stations.map(station=>{
     const slots=all.filter(m=>m.stations.includes(station));
     return `<tr><td><strong>${esc(station)}</strong></td><td>${slots.length} 位</td><td>${S.result?num(slots.reduce((sum,slot)=>sum+(scheduled.get(slot.id)||0),0)):'—'}</td></tr>`;
   }).join('')}</tbody></table></div></section>`;
 }
 return `<div class="counts-line"><span>设备总数<strong>${all.length}</strong></span><span>生产中<strong>${all.filter(m=>m.status==='生产中').length}</strong></span><span>空闲<strong>${all.filter(m=>m.status==='空闲').length}</strong></span><span>故障 / 维修 / 异常<strong>${all.filter(m=>!['生产中','空闲'].includes(m.status)).length}</strong></span></div><section class="panel"><div class="panel-heading"><h2>设备台账</h2><span class="tiny">点击设备，查看在制与后续安排</span></div><div class="controls"><input id="search" class="search" placeholder="搜索设备、工站或工艺" aria-label="搜索设备" value="${esc(S.query)}"><select id="filter-station" aria-label="筛选工站">${stationOptions(S.filterStation)}</select><select id="filter-status" aria-label="筛选状态"><option value="">全部状态</option>${[...new Set(all.map(m=>m.status))].map(s=>`<option ${s===S.filterStatus?'selected':''}>${esc(s)}</option>`).join('')}</select></div><div class="table-wrap"><table><thead><tr><th>设备编号</th><th>归属工站</th><th>当前状态</th><th>当前工艺</th><th>产能 / UPH</th><th>在制批次</th><th>估算剩余负荷</th><th>本方案任务</th><th></th></tr></thead><tbody>${ms.slice(S.page*PAGE,(S.page+1)*PAGE).map(m=>{const load=Math.max(0,(parse(m.ready)-parse(S.data.snapshot))/3600000);return `<tr><td class="device-id">${esc(m.id)}</td><td title="${esc(m.stations.join(' / '))}">${esc(m.stations.slice(0,2).join(' / ')||'未归属')}${m.stations.length>2?' …':''}</td><td>${badge(m.status)}</td><td>${esc(m.route||'—')}</td><td>${m.uph==null?'—':num(m.uph)}</td><td>${m.wipCount}</td><td><span class="load-line"><i style="width:${Math.min(100,load/24*100)}%"></i></span>${num(load)}h</td><td>${(S.result?.schedule||[]).filter(r=>r['设备']===m.id).length}</td><td><button class="text-button" data-machine="${esc(m.id)}">查看 ↗</button></td></tr>`;}).join('')||'<tr><td colspan="9" class="empty">没有符合条件的设备。</td></tr>'}</tbody></table></div>${pagination(ms.length)}</section><p class="tiny">设备状态来自数据快照；负荷按 WIP 估算，条带上限为 24 小时，不代表实时加工进度。</p>`;
}
function downloadLink(file,name,primary=false){return `<a class="${primary?'primary':'secondary'}" href="/api/jobs/${S.job.id}/files/${encodeURIComponent(file)}" download>${esc(name)} ↓</a>`;}
function results(){
 if(!S.result)return noData('生成六工站排产方案后，即可按批次查看本次导入数据的流转回放。','返回工作台');
 const canReplay=!!S.result.batchFlow, real=S.result.batchFlow?.mode==='order-plan';
 const showFlow=canReplay&&S.resultTab==='flow';
 const showOverview=canReplay&&S.resultTab==='overview';
 const tabs=`<div class="result-tabs">${canReplay?`<button data-result-tab="overview" class="${showOverview?'active':''}">计划总览</button><button data-result-tab="flow" class="${showFlow?'active':''}">批次流转</button>`:''}<button data-result-tab="schedule" class="${!showFlow&&!showOverview&&S.resultTab!=='unscheduled'?'active':''}">排产明细</button><button data-result-tab="unscheduled" class="${S.resultTab==='unscheduled'?'active':''}">未排原因 · ${num(S.result.summary.unscheduled)}</button></div>`;
 const heading=`<div class="result-board-toolbar">${tabs}<div class="result-downloads">${downloadLink('summary.xlsx','下载 Excel',true)}${real?'':downloadLink('results.zip','全部结果')}</div></div>`;
 if(showFlow)return `<section class="panel">${heading}<div id="package-flow" class="package-flow"></div></section>`;
 if(showOverview)return `<section class="panel">${heading}<div id="package-overview" class="package-overview"></div></section>`;
 const r=S.result,s=r.summary,rows=currentRows();
 const sortArrow=(key)=>{if(S.sortKey!==key)return' <span class="sort-arrow neutral">⇅</span>';return S.sortDir===1?' <span class="sort-arrow asc">↑</span>':' <span class="sort-arrow desc">↓</span>';};
 const scheduleHeaders=['批次','工站','工艺路线','设备','数量','开始时间','完成时间','加工 / 分钟'];
 const unscheduledHeaders=['批次','下一工站','工艺路线','数量','未排原因'];
 const headers=S.resultTab==='unscheduled'?unscheduledHeaders:scheduleHeaders;
 return `<div class="result-summary"><div><span class="ready">✓ 排产完成</span><h2 style="margin-top:9px">${S.job.station?esc(S.job.station):'全部工站'}生产安排</h2><small>${S.job.strategy==='quick'?'快速生成':'均衡优化'} · ${esc(S.job.dataset_filename||S.dataset?.filename||'历史数据集')}</small></div><div><small>已安排批次</small><strong class="value">${num(s.scheduled)}</strong></div><div><small>暂未安排</small><strong class="value">${num(s.unscheduled)}</strong></div><div><small>${real?'使用产能位':'使用设备'}</small><strong class="value">${num(s.machinesUsed)}</strong></div></div><section class="panel">${heading}<div class="controls" style="padding-top:18px"><select id="filter-station" aria-label="筛选结果工站">${stationOptions(S.filterStation)}</select><input id="filter-query" class="search" placeholder="搜索批次、设备、工站…" aria-label="模糊搜索批次和设备" value="${esc(S.filterQuery)}" style="max-width:240px"><span class="tiny">所有时间按北京时间（UTC+8）展示</span></div><div class="table-wrap"><table><thead><tr>${headers.map(h=>`<th class="sortable" data-sort="${esc(h==='批次'?'job_id':h==='加工 / 分钟'?'加工时间(分钟)':h)}">${real&&h==='设备'?'产能位':esc(h)}${sortArrow(h==='批次'?'job_id':h==='加工 / 分钟'?'加工时间(分钟)':h)}</th>`).join('')}</tr></thead><tbody>${rows.slice(S.page*PAGE,(S.page+1)*PAGE).map(j=>S.resultTab==='unscheduled'?`<tr><td>${esc(j.job_id)}</td><td>${esc(j['下一工站'])}</td><td>${esc(j['工艺路线'])}</td><td>${num(j['数量'])}</td><td>${esc(j['未排原因'])}</td></tr>`:`<tr><td>${esc(j.job_id)}</td><td>${esc(j['工站'])}</td><td>${esc(j['工艺路线'])}</td><td>${real?esc(j['设备']):`<button class="text-button" data-machine="${esc(j['设备'])}">${esc(j['设备'])}</button>`}</td><td>${num(j['数量'])}</td><td>${date(j['开始时间'])}</td><td>${date(j['完成时间'])}</td><td>${num(j['加工时间(分钟)'])}</td></tr>`).join('')||'<tr><td colspan="8" class="empty">当前范围没有记录。</td></tr>'}</tbody></table></div>${pagination(rows.length)}</section><div class="file-list">${r.files.filter(f=>S.resultTab!=='flow'&&S.resultTab!=='overview'&&f.kind==='xlsx'&&f.station&&(!S.filterStation||f.station===S.filterStation)).map(f=>downloadLink(f.id,f.station+' 工作簿')).join('')}</div>`;
}
function history(){return `<section class="panel"><div class="panel-heading"><h2>排产任务记录</h2><button id="refresh-history" class="secondary">刷新记录 ↻</button></div><div class="table-wrap"><table><thead><tr><th>任务编号</th><th>数据集</th><th>排产范围</th><th>方案偏好</th><th>提交时间</th><th>状态</th><th>操作</th></tr></thead><tbody>${S.jobs.map(j=>`<tr><td>${j.id.slice(0,8)}</td><td>${esc(j.dataset_filename||S.datasets.find(d=>d.id===j.dataset_id)?.filename||'历史数据集')}</td><td>${esc(j.station||'全部工站')}</td><td>${j.strategy==='quick'?'快速生成':'均衡优化'}</td><td>${date(j.created_at)}</td><td>${badge(j.status)}</td><td><button class="text-button" data-job="${j.id}">${j.status==='succeeded'?'查看方案':'查看状态'} ↗</button></td></tr>`).join('')||'<tr><td colspan="7" class="empty">还没有排产任务，导入数据后生成第一份方案。</td></tr>'}</tbody></table></div></section>`;}
function tablesCell(r,c){return `<td>${esc(String(r[c]??''))}</td>`;}
async function editPriority(order,current){
 const value=prompt(`修改制造单「${order}」的优先级（数字越大越优先）：`,current);
 if(value===null)return;
 const text=String(value).trim();
 if(text===''){error('优先级不能为空。');return;}
 const priority=Number(text);
 if(!Number.isFinite(priority)){error('优先级必须是数字。');return;}
 const table=S.tables.find(t=>t.type==='优先级表');
 if(!table){error('未找到优先级表，无法保存。');return;}
 try{
  await api(`/api/tables/${table.id}/priority`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({order,priority})});
  const rec=(S.tablesData?.records||[]).find(r=>String(r['制造单号']??'').trim()===order);
  if(rec)rec['优先级']=priority;
  render();
  toast('优先级已保存，新的优先级尚未重新排产，请到工作台重新触发排产。');
 }catch(e){error(e.message);}
}
function tablesCurrentRows(){if(!S.tablesData||!S.tablesData.records)return[];let rows=S.tablesData.records;if(S.tablesSearch){const q=S.tablesSearch.toLowerCase();rows=rows.filter(r=>Object.values(r).some(v=>String(v??'').toLowerCase().includes(q)));}if(S.tablesSortKey){const k=S.tablesSortKey,d=S.tablesSortDir;rows=[...rows].sort((a,b)=>{const va=a[k],vb=b[k];if(va==null&&vb==null)return 0;if(va==null)return 1;if(vb==null)return -1;if(typeof va==='number'&&typeof vb==='number')return (va-vb)*d;const sa=String(va),sb=String(vb);return sa.localeCompare(sb,'zh-CN')*d;});}return rows;}
function tablesPagination(count){const total=Math.max(1,Math.ceil(count/PAGE));return `<div class="pagination"><span>共 ${num(count)} 条 · 第 ${S.tablesPage+1} / ${total} 页</span><div><button id="tables-prev" ${!S.tablesPage?'disabled':''}>← 上一页</button><span class="page-jump"><input id="tables-page-input" type="number" min="1" max="${total}" value="${S.tablesPage+1}" aria-label="跳转到页码" title="输入页码后按回车跳转"><span>/${total} 页</span></span><button id="tables-next" ${(S.tablesPage+1)*PAGE>=count?'disabled':''}>下一页 →</button></div></div>`;}
function tablesSortArrow(key){if(S.tablesSortKey!==key)return' <span class="sort-arrow neutral">⇅</span>';return S.tablesSortDir===1?' <span class="sort-arrow asc">↑</span>':' <span class="sort-arrow desc">↓</span>';}
function uploadHistory(){
 const records=[
   ...S.datasets.map(d=>({id:d.id,kind:'datasets',name:d.filename,type:'统一数据集',time:d.created_at})),
   ...S.uploadRecords.filter(t=>t.source==='手动导入').map(t=>({id:t.id,kind:'tables',name:t.filename||t.type,type:t.type,time:t.created_at}))
 ].sort((a,b)=>String(b.time).localeCompare(String(a.time)));
 return `<details class="panel upload-history" id="upload-history" ${S.historyOpen?'open':''}>
   <summary><span>上传记录</span><span class="upload-history-count">${records.length} 条</span><span class="upload-history-chevron" aria-hidden="true"></span></summary>
   <div class="table-wrap"><table><thead><tr><th>文件名</th><th>类型</th><th>上传时间</th><th>操作</th></tr></thead>
   <tbody>${records.map(r=>`<tr><td>${esc(r.name)}</td><td>${esc(r.type)}</td><td>${parse(r.time).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})}</td><td><button class="text-button delete-upload" data-delete-upload="${r.id}" data-kind="${r.kind}" aria-label="删除 ${esc(r.name)} 的上传记录">删除</button></td></tr>`).join('')||'<tr><td colspan="4" class="empty">暂无上传记录。</td></tr>'}</tbody></table></div></details>`;
}
function datatables(){
 if(isOrderMes(S.dataset)){
  const d=S.dataset;
  return `${uploadHistory()}<section class="panel overview-panel"><div class="panel-heading"><h2>订单级 MES 工作簿</h2><button class="secondary" data-view="workspace">返回调度工作区 →</button></div>
   <div class="dataset-body"><div class="file-heading"><span class="file-icon">XLSX</span><div><strong>${esc(d.filename)}</strong><p>计划起点 ${date(d.snapshot)}</p></div></div>
   ${formatCheck(d)}<div class="sheet-table">${d.sheets.map(s=>`<div><span>${esc(s.name)}</span><span>${num(s.rows)} 行</span></div>`).join('')}</div>
   <div class="upload-note"><span>读取「订单」「工站产能」「订单工站需求」生成计划。</span>
   <label class="secondary" for="unified-upload">${S.tablesUploading?'正在导入…':'上传新工作簿'}</label><input class="file-input" id="unified-upload" type="file" accept=".xlsx" ${S.tablesUploading?'disabled':''}></div></div></section>`;
 }
 const tableTypes=Object.keys(S.tablesDefs);
 const tabs=tableTypes.map(type=>{
  const def=S.tablesDefs[type];
  const existing=S.tables.find(t=>t.type===type);
  return `<button class="table-tab ${S.tablesActiveTab===type?'active':''}" data-table-type="${type}">
   <span class="table-tab-label">${def.label}</span>
   ${existing?`<span class="table-tab-badge">${existing.rows}行</span>`:'<span class="table-tab-badge empty-tab">—</span>'}
  </button>`;
 }).join('');
 const activeTab=S.tablesActiveTab;
 const activeDef=S.tablesDefs[activeTab];
 const activeExisting=S.tables.find(t=>t.type===activeTab);
 const isPriority=activeTab==='优先级表';
 let mainContent='';
 if(!activeTab){
  mainContent=`<div class="empty"><span class="empty-mark">↗</span><h2>选择左侧数据表开始</h2><p>请从左侧选择一个数据表类型，上传对应的 Excel 文件或从统一数据集中提取。</p></div>`;
 }else{
  const columns=activeDef?.columns||[];
  const colTips=columns.map(c=>`<div class="column-tip"><strong>${esc(c.name)}</strong><span class="column-type">${esc(c.type)}</span>${c.required?'<span class="column-required">必填</span>':'<span class="column-optional">选填</span>'}<p>${esc(c.hint)}</p></div>`).join('');
  const uploadArea=activeExisting?`<div class="table-has-data"><span class="check-icon">✓</span><span>已导入 <strong>${activeExisting.rows}</strong> 行数据 · ${activeExisting.dataset_id?'来自统一数据集':'手动导入'}</span><button class="secondary" id="reupload-table" data-table-type="${activeTab}">重新上传</button><input class="file-input" id="table-upload" type="file" accept=".xlsx"><button class="secondary" id="delete-table" data-table-type="${activeTab}" style="color:#b8463c">删除</button></div>`:`<label class="dropzone table-dropzone" id="table-dropzone" tabindex="0" role="button" aria-label="上传 ${activeDef?.label}"><span class="upload-icon">↑</span><strong>${S.tablesUploading?'正在上传并校验…':'拖入 Excel 文件，或 <span class="browse">选择文件</span>'}</strong><small>仅支持 .xlsx 单表文件 · 最大 20 MB</small><input class="file-input" id="table-upload" type="file" accept=".xlsx" ${S.tablesUploading?'disabled':''}></label>`;
  mainContent=`<div class="table-header"><h2>${activeDef?.label||''}</h2><p>${activeDef?.description||''}</p></div>
   <div class="table-upload-section">${uploadArea}</div>
   <details class="table-columns-detail"><summary>字段说明（${columns.length}个字段）</summary><div class="column-tips-grid">${colTips}</div></details>
   ${activeExisting?`<div class="table-data-section"><div class="controls"><input id="tables-search" class="search" placeholder="搜索数据…" aria-label="模糊搜索数据" value="${esc(S.tablesSearch)}" style="max-width:280px"><span class="tiny">共 ${num(activeExisting.rows)} 行</span>${isPriority?'<span class="tiny" style="color:#087f83">数字越大越优先；保存后请到工作台重新排产</span>':''}</div><div class="table-wrap"><table><thead><tr>${(S.tablesData?.columns||[]).map(c=>`<th class="sortable" data-tables-sort="${esc(c)}">${esc(c)}${tablesSortArrow(c)}</th>`).join('')}${isPriority?'<th>操作</th>':''}</tr></thead><tbody>${(()=>{const rows=tablesCurrentRows();return rows.slice(S.tablesPage*PAGE,(S.tablesPage+1)*PAGE).map(r=>`<tr>${(S.tablesData?.columns||[]).map(c=>tablesCell(r,c)).join('')}${isPriority?`<td><button class="text-button" data-edit-priority="${esc(r['制造单号']??'')}" data-value="${esc(String(r['优先级']??''))}">修改优先级</button></td>`:''}</tr>`).join('')||'<tr><td colspan="'+(S.tablesData?.columns?.length||1)+(isPriority?1:0)+'" class="empty">没有匹配的数据。</td></tr>';})()}</tbody></table></div>${tablesPagination(tablesCurrentRows().length)}</div>`:''}`;
 }
 const assembly=tablesReady()&&(!S.dataset||isShiftMes(S.dataset))
  ? `<div class="panel assemble-tables">${S.dataset?'':snapshotField()}<button class="secondary" id="assemble-tables" ${S.tablesUploading||S.submitting?'disabled':''}>用当前数据表组装数据集</button></div>`:'';
 return `${uploadHistory()}${assembly}<div class="datatables-layout">
  <div class="datatables-sidebar">
   <div class="datatables-sidebar-head"><h3>数据表</h3><span class="tiny">${new Set(S.tables.map(t=>t.type)).size} / ${tableTypes.length} 已导入</span></div>
   <div class="datatables-tabs">${tabs}</div>
   <div class="datatables-sidebar-foot">
    <div class="unified-section">
     <h4>统一导入</h4>
     <p class="tiny">上传完整数据集自动填充各表</p>
     <label class="dropzone unified-dropzone" id="unified-dropzone" tabindex="0" role="button" aria-label="上传统一数据集"><span class="upload-icon" style="width:28px;height:28px;font-size:16px">↑</span><strong>上传 .xlsx 数据集</strong><small>自动填充各表</small><input class="file-input" id="unified-upload" type="file" accept=".xlsx" ${S.tablesUploading?'disabled':''}></label>
     ${S.datasets.length?`<div class="unified-existing"><p class="tiny">或从已导入数据集提取：</p><select id="unified-dataset-select" style="width:100%;font-size:11px;min-height:34px"><option value="">选择数据集…</option>${S.datasets.map(d=>`<option value="${d.id}">${esc(d.filename)}</option>`).join('')}</select><button class="secondary" id="extract-unified" style="width:100%;margin-top:6px">提取数据表</button></div>`:''}
    </div>
   </div>
  </div>
  <div class="datatables-main">${mainContent}</div>
 </div>`;
}
async function selectDataset(id,restore=true){const token=++loadVersion;clearTimeout(pollTimer);S.dataset=S.datasets.find(d=>d.id===id)||null;++tableRequest;S.tablesData=null;updateCurrentTables();S.data=null;S.result=null;S.job=null;S.page=0;S.filterStation='';S.station='';S.query='';S.filterStatus='';S.filterQuery='';S.sortKey='';S.sortDir=1;if(!S.dataset){if(S.view==='datatables')await selectTableTab(S.tablesActiveTab);else render();return;}try{const data=await api(`/api/datasets/${id}/dashboard`);if(token!==loadVersion)return;S.data=data;if(restore){const latest=S.jobs.find(j=>j.dataset_id===id);if(latest)await selectJob(latest,false,token);}if(S.view==='datatables')await selectTableTab(S.tablesActiveTab);else render();}catch(e){if(token===loadVersion){error(e.message);render();}}}
async function selectJob(j,navigate=true,token=loadVersion){clearTimeout(pollTimer);try{if(S.dataset?.id!==j.dataset_id){const selection=selectDataset(j.dataset_id,false);token=loadVersion;await selection;}if(token!==loadVersion)return;S.job=j;S.result=null;S.page=0;S.filterStation='';S.filterQuery='';S.sortKey='';S.sortDir=1;if(j.status==='succeeded'){const r=await api(`/api/jobs/${j.id}/result`);if(token!==loadVersion||S.job?.id!==j.id)return;S.result=r;if(navigate){S.view='results';S.resultTab=r.batchFlow?'overview':'schedule';}}else if(['running','queued'].includes(j.status))pollTimer=setTimeout(poll,1400);render();}catch(e){error(e.message);}}
async function poll(){const id=S.job?.id,token=loadVersion;if(!id)return;try{const j=await api(`/api/jobs/${id}`);if(token!==loadVersion||S.job?.id!==id)return;j.dataset_filename=S.job.dataset_filename;S.job=j;S.jobs=S.jobs.map(x=>x.id===id?j:x);if(j.status==='succeeded'){const r=await api(`/api/jobs/${id}/result`);if(token!==loadVersion||S.job?.id!==id)return;S.result=r;toast('排产方案已生成，可点击查看方案');}if(['queued','running'].includes(j.status)){renderJob();}else{render();}if(['queued','running'].includes(j.status))pollTimer=setTimeout(poll,1700);}catch(e){if(token===loadVersion){error('暂时无法获取任务状态，正在重新连接。');pollTimer=setTimeout(poll,3500);}}}
async function heartbeat(){
 try{
   await api('/api/health');
 }catch{
   if(S.online){
     S.online=false;
     ++loadVersion;
     clearTimeout(pollTimer);
     S.datasets=[];S.jobs=[];S.tables=[];S.uploadRecords=[];S.tablesData=null;
     S.dataset=null;S.data=null;S.job=null;S.result=null;
     error('RTD 服务已停止。上传记录已保存在本机，重新启动服务后可继续查看。');
     render();
   }
   return;
 }
 if(S.online)return;
 S.online=true;
 error('');
 try{
   const [datasets,jobs]=await Promise.all([api('/api/datasets'),api('/api/jobs')]);
   S.datasets=datasets.items;S.jobs=jobs.items;
   await loadTables();
   await selectDataset(S.datasets[0]?.id);
   showStorageWarnings(datasets,jobs);
 }catch(e){error(`RTD 服务已连接，但数据加载失败：${e.message}`);render();}
}
async function upload(file){if(!file||S.uploading)return;if(!file.name.toLowerCase().endsWith('.xlsx'))return error('数据集格式检查未通过：请选择 .xlsx 工作簿。');if(file.size>20*1024*1024)return error('数据集格式检查未通过：文件超过 20 MB，请拆分后上传。');S.uploading=true;error('');render();try{const d=await api('/api/datasets',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-Upload-Name':encodeURIComponent(file.name)},body:file});S.datasets.unshift(d);await selectDataset(d.id,false);await loadTables();toast('数据集已通过检查，可以开始排产');}catch(e){error(`数据集格式检查未通过：${e.message}`);}finally{S.uploading=false;render();}}
async function loadTables(){
 const version=++tableListRequest;
 try{
   const [defs, tables]=await Promise.all([api('/api/tables/defs'),api('/api/tables')]);
   if(version!==tableListRequest)return;
   S.tablesDefs=defs.defs;
   S.uploadRecords=tables.items;
   updateCurrentTables();
 }catch(e){
   if(version!==tableListRequest)return;
   error(e.message);
 }
 const type=Object.hasOwn(S.tablesDefs,S.tablesActiveTab)?S.tablesActiveTab:Object.keys(S.tablesDefs)[0]||'';
 if(S.view==='datatables')await selectTableTab(type);
 else render();
}
async function selectTableTab(type){
 const request=++tableRequest;
 S.tablesActiveTab=type;
 S.tablesData=null;
 S.tablesPage=0;S.tablesSearch='';S.tablesSortKey='';S.tablesSortDir=1;
 const table=S.tables.find(t=>t.type===type);
 render();
 if(!table)return;
 try{
   const data=await api('/api/tables/'+table.id);
   if(request!==tableRequest)return;
   S.tablesData=data;
 }catch(e){
   if(request!==tableRequest)return;
   error(e.message);
 }
 render();
}
async function uploadTableFile(file,type){if(!file||S.tablesUploading)return;if(!file.name.toLowerCase().endsWith('.xlsx'))return error('仅支持 .xlsx 文件。');if(file.size>20*1024*1024)return error('文件超过 20 MB，请拆分后上传。');S.tablesUploading=true;error('');render();try{await api('/api/tables',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-Upload-Name':encodeURIComponent(file.name),'X-Table-Type':encodeURIComponent(type)},body:file});await loadTables();toast('数据表已通过校验，可以查看数据');}catch(e){error(`数据表校验未通过：${e.message}`);}finally{S.tablesUploading=false;render();}}
async function deleteUpload(kind,id){
 const record=kind==='datasets'?S.datasets.find(d=>d.id===id):S.uploadRecords.find(t=>t.id===id);
 if(!record)return;
 const name=record.filename||record.type;
 const detail=kind==='datasets'?'从此文件提取的数据表也会移除，已有排产任务及结果仍可回看。':'其他上传记录会保留。';
 if(!confirm(`删除“${name}”的上传记录？\n${detail}`))return;
 try{
   await api('/api/'+kind+'/'+id,{method:'DELETE'});
   if(kind==='datasets'){
     S.datasets=S.datasets.filter(d=>d.id!==id);
     if(S.dataset?.id===id)await selectDataset(S.datasets[0]?.id);
   }
   await loadTables();
   toast('上传记录已删除');
 }catch(e){error(e.message);}
}
async function uploadUnifiedFile(file){if(!file||S.tablesUploading)return;if(!file.name.toLowerCase().endsWith('.xlsx'))return error('仅支持 .xlsx 工作簿。');if(file.size>20*1024*1024)return error('文件超过 20 MB，请拆分后上传。');S.tablesUploading=true;error('');render();try{const d=await api('/api/datasets',{method:'POST',headers:{'Content-Type':'application/octet-stream','X-Upload-Name':encodeURIComponent(file.name)},body:file});S.datasets.unshift(d);await selectDataset(d.id,false);await loadTables();toast(isOrderMes(d)?'订单级 MES 已导入，可以生成排产方案':'统一数据集已导入，各数据表已自动填充');}catch(e){error(`数据集导入失败：${e.message}`);}finally{S.tablesUploading=false;render();}}
async function extractFromDataset(datasetId){if(!datasetId)return error('请先选择数据集。');S.tablesUploading=true;error('');render();try{const result=await api('/api/tables/from-unified',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dataset_id:datasetId})});await loadTables();if(S.dataset?.id!==datasetId)await selectDataset(datasetId);toast(`已从数据集提取 ${result.items.length} 张数据表`);}catch(e){error(e.message);}finally{S.tablesUploading=false;render();}}
async function assembleCurrentTables(){
 if(!S.dataset&&!S.assembleSnapshot)throw Error('请先填写排产快照时间（北京时间）。');
 const ds=await api('/api/tables/assemble',{method:'POST',headers:{'Content-Type':'application/json'},
   body:JSON.stringify({dataset_id:S.dataset?.id||'',snapshot:S.assembleSnapshot})});
 S.datasets.unshift(ds);
 await selectDataset(ds.id,false);
 await loadTables();
 return ds;
}
async function submit(){
 if(S.submitting)return;
 S.submitting=true;error('');render();
 try{
   if(!S.dataset)await assembleCurrentTables();
   const j=await api('/api/jobs',{method:'POST',headers:{'Content-Type':'application/json'},
     body:JSON.stringify({dataset_id:S.dataset.id,strategy:isContinuousMes(S.dataset)?'quick':S.strategy,station:isContinuousMes(S.dataset)?'':S.station})});
   j.dataset_filename=S.dataset.filename;
   S.jobs.unshift(j);
   await selectJob(j,false);
   $('#job-status').scrollIntoView({block:'start',behavior:'smooth'});
 }catch(e){error(e.message);}
 finally{S.submitting=false;render();}
}
function bind(){
 const history=$('#upload-history');
 if(history)history.ontoggle=()=>{if(history.isConnected)S.historyOpen=history.open;};
 document.querySelector('[data-upload-history]')?.addEventListener('click',async()=>{
   S.historyOpen=true;S.view='datatables';localStorage.setItem('rtd-view',S.view);await loadTables();
   $('#upload-history summary')?.focus();
 });
 $('#upload')?.addEventListener('change',e=>upload(e.target.files[0]));const zone=$('#dropzone');if(zone){zone.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();$('#upload').click();}});zone.addEventListener('dragover',e=>{e.preventDefault();zone.classList.add('dragging');});zone.addEventListener('dragleave',()=>zone.classList.remove('dragging'));zone.addEventListener('drop',e=>{e.preventDefault();zone.classList.remove('dragging');upload(e.dataTransfer.files[0]);});}
 $('#run')?.addEventListener('click',submit);$('#run-station')?.addEventListener('change',e=>S.station=e.target.value);
 $('#filter-station')?.addEventListener('change',e=>{S.filterStation=e.target.value;S.page=0;render();});
 $('#filter-status')?.addEventListener('change',e=>{S.filterStatus=e.target.value;S.page=0;render();});
 $('#search')?.addEventListener('input',e=>{const p=e.target.selectionStart;S.query=e.target.value;S.page=0;render();$('#search').focus();$('#search').setSelectionRange(p,p);});
 $('#filter-query')?.addEventListener('input',e=>{const p=e.target.selectionStart;S.filterQuery=e.target.value;S.page=0;render();$('#filter-query').focus();$('#filter-query').setSelectionRange(p,p);});
 const pageInput=$('#page-input');
 pageInput?.addEventListener('keydown',e=>{
   if(e.key!=='Enter')return;
   const page=Number(pageInput.value);
   if(Number.isInteger(page)&&page>=1&&page<=Number(pageInput.max)){S.page=page-1;render();}
   else pageInput.value=S.page+1;
 });
 pageInput?.addEventListener('blur',()=>{
   const page=Number(pageInput.value);
   if(!Number.isInteger(page)||page<1||page>Number(pageInput.max))pageInput.value=S.page+1;
 });
 $('#prev')?.addEventListener('click',()=>{S.page--;render();});$('#next')?.addEventListener('click',()=>{S.page++;render();});
 $('#refresh-history')?.addEventListener('click',async()=>{try{const jobs=await api('/api/jobs');S.jobs=jobs.items;render();showStorageWarnings(jobs);}catch(e){error(e.message);}});
 $('#job-collapse')?.addEventListener('click',()=>{S.jobCollapsed=!S.jobCollapsed;render();});
 const toggleBtn=$('#assistant-toggle');if(toggleBtn)toggleBtn.onclick=()=>{S.assistantOpen=!S.assistantOpen;render();};
 const shade=$('#assistant-shade');if(shade)shade.onclick=()=>{S.assistantOpen=false;render();};
 document.querySelectorAll('th.sortable').forEach(th=>{th.addEventListener('click',()=>{const key=th.dataset.sort||th.dataset.tablesSort;if(!key)return;const isTables=!!th.dataset.tablesSort;if(isTables){if(S.tablesSortKey===key){S.tablesSortDir=-S.tablesSortDir;}else{S.tablesSortKey=key;S.tablesSortDir=1;}S.tablesPage=0;}else{if(S.sortKey===key){S.sortDir=-S.sortDir;}else{S.sortKey=key;S.sortDir=1;}S.page=0;}render();});});
 $('#table-upload')?.addEventListener('change',e=>{const file=e.target.files[0];if(file)uploadTableFile(file,S.tablesActiveTab);});
 const tableZone=$('#table-dropzone');if(tableZone){tableZone.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();$('#table-upload').click();}});tableZone.addEventListener('dragover',e=>{e.preventDefault();tableZone.classList.add('dragging');});tableZone.addEventListener('dragleave',()=>tableZone.classList.remove('dragging'));tableZone.addEventListener('drop',e=>{e.preventDefault();tableZone.classList.remove('dragging');uploadTableFile(e.dataTransfer.files[0],S.tablesActiveTab);});}
 $('#unified-upload')?.addEventListener('change',e=>{const file=e.target.files[0];if(file)uploadUnifiedFile(file);});
 const uniZone=$('#unified-dropzone');if(uniZone){uniZone.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();$('#unified-upload').click();}});uniZone.addEventListener('dragover',e=>{e.preventDefault();uniZone.classList.add('dragging');});uniZone.addEventListener('dragleave',()=>uniZone.classList.remove('dragging'));uniZone.addEventListener('drop',e=>{e.preventDefault();uniZone.classList.remove('dragging');uploadUnifiedFile(e.dataTransfer.files[0]);});}
 $('#extract-unified')?.addEventListener('click',()=>{const v=$('#unified-dataset-select')?.value;if(v)extractFromDataset(v);});
 $('#assemble-snapshot')?.addEventListener('input',e=>{S.assembleSnapshot=e.target.value;});
 $('#assemble-tables')?.addEventListener('click',async()=>{
   if(S.tablesUploading)return;
   S.tablesUploading=true;error('');render();
   try{await assembleCurrentTables();toast('数据集已组装，可到工作台生成排产方案');}
   catch(e){error(e.message);}
   finally{S.tablesUploading=false;render();}
 });
 $('#tables-search')?.addEventListener('input',e=>{const p=e.target.selectionStart;S.tablesSearch=e.target.value;S.tablesPage=0;render();$('#tables-search').focus();$('#tables-search').setSelectionRange(p,p);});
 $('#tables-prev')?.addEventListener('click',()=>{S.tablesPage--;render();});$('#tables-next')?.addEventListener('click',()=>{S.tablesPage++;render();});
 $('#tables-page-input')?.addEventListener('keydown',e=>{if(e.key==='Enter'){const rows=tablesCurrentRows();const total=Math.max(1,Math.ceil(rows.length/PAGE));const v=parseInt(e.target.value);if(v>=1&&v<=total){S.tablesPage=v-1;render();}}});
 $('#tables-page-input')?.addEventListener('blur',e=>{const rows=tablesCurrentRows();const total=Math.max(1,Math.ceil(rows.length/PAGE));const v=parseInt(e.target.value);if(v<1||v>total||isNaN(v)){e.target.value=S.tablesPage+1;}});
}
function openMachine(id){const data=(S.view==='results'?S.result:null)||S.data;const m=data?.machines.find(m=>m.id===id);if(!m)return;lastFocus=document.activeElement;const wip=data.wip.filter(w=>w['设备']===id),schedule=(S.result?.schedule||[]).filter(j=>j['设备']===id);
 $('#drawer').innerHTML=`<button class="close" id="close" aria-label="关闭设备详情">×</button><div class="eyebrow">设备档案 / EQUIPMENT</div><h2>${esc(m.id)}</h2>${badge(m.status)}<p>${esc(m.stations.join(' / ')||'未归属工站')}</p><div class="device-stats"><div><small>标准产能 / UPH</small><strong>${m.uph==null?'—':num(m.uph)}</strong></div><div><small>估算在制释放</small><strong>${date(m.ready)}</strong></div><div><small>在制批次</small><strong>${wip.length}</strong></div><div><small>本方案任务</small><strong>${schedule.length}</strong></div></div>${isShiftMes(data)?`<h3>实际产能</h3><p>${Object.entries(m.capacities||{}).map(([process,capacity])=>`${esc(process)} · ${num(capacity)} 件/${m.stations.includes('TP')?'日':'班'}`).join('<br>')}</p>`:`<h3>设备限制</h3><div class="chips"><span class="chip">${m.noLarge?'不支持 >4mm 芯片':'无大芯片限制'}</span><span class="chip">${m.noDouble?'不支持双芯':'无双芯限制'}</span></div><h3>登记维修窗口</h3><p>${m.downtimes.map(([a,b])=>`${date(a)} — ${date(b)}`).join('<br>')||'无登记维修窗口'}</p>`}<h3>在制批次</h3>${wip.map(w=>`<div class="task-detail"><strong>${esc(w['制造单号'])} #${esc(w['批次'])}</strong>${esc(w['工艺路线'])} · ${num(w['数量'])} 件<br>投产 ${date(w['投产时间'])}</div>`).join('')||'<p>无在制记录</p>'}<h3>本方案后续任务</h3>${schedule.map(j=>`<div class="task-detail"><strong>${esc(j.job_id)}</strong>${esc(j['工艺路线'])} · ${num(j['数量'])} 件<br>${date(j['开始时间'])} — ${date(j['完成时间'])}</div>`).join('')||'<p>未安排新任务</p>'}`;
 $('#drawer').hidden=false;$('#shade').hidden=false;document.body.style.overflow='hidden';$('#close').onclick=closeDrawer;$('#close').focus();}
function closeDrawer(){$('#drawer').hidden=true;$('#shade').hidden=true;document.body.style.overflow='';lastFocus?.focus();}
document.addEventListener('keydown',e=>{const drawer=$('#drawer');if(!drawer||drawer.hidden)return;if(e.key==='Escape')closeDrawer();if(e.key==='Tab'){e.preventDefault();$('#close').focus();}});$('#shade').onclick=closeDrawer;
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.deleteUpload){await deleteUpload(b.dataset.kind,b.dataset.deleteUpload);}else if(b.dataset.view){S.view=b.dataset.view;S.page=0;localStorage.setItem('rtd-view',S.view);if(b.dataset.view==='datatables'){await loadTables();}else{if(b.dataset.view==='results')S.resultTab=S.result?.batchFlow?'overview':'schedule';render();}}else if(b.dataset.strategy){S.strategy=b.dataset.strategy;render();}else if(b.dataset.resultTab){S.resultTab=b.dataset.resultTab;S.page=0;render();}else if(b.dataset.machine)openMachine(b.dataset.machine);else if(b.dataset.job){const j=S.jobs.find(j=>j.id===b.dataset.job);if(j)selectJob(j);}else if(b.dataset.editPriority){await editPriority(b.dataset.editPriority,b.dataset.value);}else if(b.id==='reupload-table'){const type=b.dataset.tableType;if(type){$('#table-upload')?.click();}}else if(b.id==='delete-table'){const type=b.dataset.tableType;const record=S.tables.find(t=>t.type===type);if(record)await deleteUpload('tables',record.id);}else if(b.dataset.tableType){selectTableTab(b.dataset.tableType);}});
$('#dataset-select').onchange=e=>{error('');selectDataset(e.target.value);};
async function init(){if(location.protocol==='file:'){
   document.title='SOT-23-13R · 批次流转回放';
   const main=document.createElement('main');
   main.className='flow-preview';
   main.innerHTML='<section class="panel package-flow"></section>';
   document.body.replaceChildren(main);
   mountBatchFlow(main.firstElementChild);
   return;
 }const savedView=localStorage.getItem('rtd-view');if(savedView)S.view=savedView;try{const health=await api('/api/health');if(health.status!=='ok')throw Error('健康检查未通过。');S.online=true;}catch(e){S.online=false;error('RTD 服务未连接，请运行对应平台的"启动RTD-Windows.cmd"或"启动RTD-macOS.command"。');render();heartbeatTimer=setInterval(heartbeat,2500);return;}try{const[datasets,jobs]=await Promise.all([api('/api/datasets'),api('/api/jobs')]);S.datasets=datasets.items;S.jobs=jobs.items;const warned=showStorageWarnings(datasets,jobs);await loadTables();if(S.datasets.length)await selectDataset(S.datasets[0].id);else render();if(warned)showStorageWarnings(datasets,jobs);}catch(e){error(`RTD 服务已连接，但数据加载失败：${e.message}`);render();}heartbeatTimer=setInterval(heartbeat,2500);}
init();
