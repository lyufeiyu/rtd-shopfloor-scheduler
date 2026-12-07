'use strict';
window.PackageOverview = (() => {
  const names = {DB:'固晶', WB:'焊线', MD:'塑封', TP:'电镀外协', CP:'切筋', TS:'测试'};
  const stationsFixed = ['DB', 'WB', 'MD', 'TP', 'CP', 'TS'];
  const zone = 'Asia/Shanghai';
  const dateTime = new Intl.DateTimeFormat('zh-CN', {timeZone:zone, year:'2-digit', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
  const tickTime = new Intl.DateTimeFormat('zh-CN', {timeZone:zone, month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23'});
  const palette = ['#137d78','#b6484c','#4a6fb5','#c07b12','#5d7d2f','#865594','#0e7490','#a0529c',
    '#c2410c','#3f6f9c','#7a8f2e','#8b5e3c','#6d28d9','#15803d','#b91c1c','#475aa7',
    '#0f766e','#b45309','#9d174d','#334155'];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  let host;
  let data = {tasks: [], orders: [], batches: [], stations: [], orderBatches: {}, orderPriority: {}};
  let orderQuery = '';
  let batchQuery = '';
  const selectedOrders = new Set();     // 空集合 = 全部制造单
  const selectedBatches = new Set();    // 空集合 = 当前制造单范围的全部批次

  function parseTime(value) {
    if (typeof value === 'number') return Number.isFinite(value) ? value : NaN;
    if (typeof value !== 'string') return NaN;
    const text = /[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : value.replace(' ', 'T') + '+08:00';
    return new Date(text).getTime();
  }

  function stationIndex(station) {
    const i = stationsFixed.indexOf(station);
    return i < 0 ? stationsFixed.length : i;
  }

  function shade(hex, ratio) {
    const n = parseInt(hex.slice(1), 16);
    const r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
    const f = c => Math.round(c * (1 - ratio * 0.45));
    return `rgb(${f(r)}, ${f(g)}, ${f(b)})`;
  }

  function build(result) {
    const tasks = [];
    const seenOrders = [];
    const seenBatches = [];
    const seenStations = [];
    const workbook = result?.batchFlow?.workbook || '';
    const orderPriority = {};
    for (const r of result?.schedule || []) {
      const o = String(r['制造单号'] ?? '');
      if (o && r['优先级'] != null && !(o in orderPriority)) orderPriority[o] = r['优先级'];
    }
    const priorityOf = order => orderPriority[order] ?? null;

    if (result && result.batchFlow && result.batchFlow.batches) {
      (result.batchFlow.stations || []).forEach(s => { if (!seenStations.includes(s)) seenStations.push(s); });
      for (const batch of result.batchFlow.batches) {
        const order = String(batch.order ?? '') || String(batch.id ?? '');
        const bid = String(batch.id ?? '');
        if (!seenOrders.includes(order)) seenOrders.push(order);
        if (!seenBatches.includes(bid)) seenBatches.push(bid);
        for (const step of batch.steps || []) {
          const start = parseTime(step.start);
          const end = parseTime(step.end);
          if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) continue;
          tasks.push({batch: bid, order, station: step.station, machine: step.machine,
            process: step.process, start, end, wip: !!step.wip, priority: priorityOf(order)});
        }
      }
    } else {
      (result?.schedule || []).forEach(row => {
        if (!row['设备'] || !row['工站']) return;
        const start = parseTime(row['开始时间']);
        const end = parseTime(row['完成时间']);
        if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return;
        const station = String(row['工站']);
        const order = String(row['制造单号'] ?? '') || String(row.job_id || row['批次'] || '');
        const bid = String(row['批次'] ?? row.job_id ?? '');
        if (!seenStations.includes(station)) seenStations.push(station);
        if (!seenOrders.includes(order)) seenOrders.push(order);
        if (!seenBatches.includes(bid)) seenBatches.push(bid);
        tasks.push({batch: bid, order, station, machine: row['设备'],
          process: row['工艺'] || '', start, end, wip: row['状态'] === '在制', priority: priorityOf(order)});
      });
    }

    const stationSet = new Set([...seenStations, ...(result?.stations || [])]);
    const stations = stationsFixed.filter(s => stationSet.has(s));
    tasks.forEach(t => { if (stationsFixed.includes(t.station) && !stations.includes(t.station)) stations.push(t.station); });
    seenStations.forEach(s => { if (!stations.includes(s)) stations.push(s); });
    const orders = [...new Set(seenOrders)].sort((a, b) => a.localeCompare(b, 'zh-CN'));
    const batches = [...new Set(seenBatches)].sort((a, b) => a.localeCompare(b, 'zh-CN', {numeric: true}));
    const orderBatches = {};
    const pairSeen = new Set();
    tasks.forEach(t => {
      const key = t.order + '\u0000' + t.batch;
      if (pairSeen.has(key)) return;
      pairSeen.add(key);
      if (!orderBatches[t.order]) orderBatches[t.order] = [];
      orderBatches[t.order].push(t.batch);
    });
    for (const k of Object.keys(orderBatches)) orderBatches[k].sort((a, b) => a.localeCompare(b, 'zh-CN', {numeric: true}));
    return {tasks, orders, batches, stations, orderBatches, orderPriority, workbook};
  }

  function orderColor(order) {
    const i = data.orders.indexOf(order);
    return palette[(i < 0 ? order.length : i) % palette.length];
  }

  function batchColor(task) {
    const base = orderColor(task.order);
    const list = data.orderBatches[task.order] || [];
    if (list.length < 2) return base;
    const j = list.indexOf(task.batch);
    return j < 0 ? base : shade(base, j / (list.length - 1));
  }

  function orderLabel() {
    return selectedOrders.size ? `${selectedOrders.size} 个制造单` : `全部 ${data.orders.length} 个`;
  }

  function batchLabel() {
    const visible = availableBatches();
    return selectedBatches.size ? `${selectedBatches.size} 个批次` : `全部 ${visible.length} 个`;
  }

  function availableBatches() {
    if (!selectedOrders.size) return data.batches;
    const set = new Set();
    for (const o of selectedOrders) (data.orderBatches[o] || []).forEach(b => set.add(b));
    return data.batches.filter(b => set.has(b));
  }

  function syncBatchSelection() {
    const visible = new Set(availableBatches());
    for (const b of [...selectedBatches]) if (!visible.has(b)) selectedBatches.delete(b);
  }

  function mount(element, result) {
    host = element;
    host.classList.add('package-overview');
    data = build(result);
    selectedOrders.clear();
    selectedBatches.clear();
    orderQuery = '';
    batchQuery = '';
    host.innerHTML = '';
    renderShell();
    bind();
    render();
  }

  document.addEventListener('click', e => {
    if (!host || !host.isConnected) return;
    host.querySelectorAll('.ov-drop-panel').forEach(panel => {
      const drop = panel.closest('.ov-drop');
      if (!panel.hidden && !e.target.closest(drop ? '#' + drop.id : '.ov-drop')) {
        panel.hidden = true;
        drop?.querySelector('.ov-drop-toggle')?.setAttribute('aria-expanded', 'false');
      }
    });
  });

  function renderShell() {
    host.innerHTML = `<div class="flow-body">
        <div class="ov-filters">
          <div class="ov-drop" id="ov-orders-drop">
            <button type="button" id="ov-orders-toggle" class="ov-drop-toggle" aria-haspopup="true" aria-expanded="false">制造单 <b id="ov-orders-label"></b> <span class="ov-chevron">▾</span></button>
            <div class="ov-drop-panel" id="ov-orders-panel" hidden>
              <input id="ov-orders-search" class="ov-orders-search" type="search" placeholder="搜索制造单编号…" aria-label="搜索制造单">
              <div class="ov-orders-actions">
                <button type="button" class="ov-mini" data-ov-orders="all">全选</button>
                <button type="button" class="ov-mini" data-ov-orders="none">清空</button>
              </div>
              <div class="ov-orders-list" id="ov-orders-list"></div>
            </div>
          </div>
          <div class="ov-drop" id="ov-batches-drop">
            <button type="button" id="ov-batches-toggle" class="ov-drop-toggle" aria-haspopup="true" aria-expanded="false">批次 <b id="ov-batches-label"></b> <span class="ov-chevron">▾</span></button>
            <div class="ov-drop-panel" id="ov-batches-panel" hidden>
              <input id="ov-batches-search" class="ov-orders-search" type="search" placeholder="搜索批次编号…" aria-label="搜索批次">
              <div class="ov-orders-actions">
                <button type="button" class="ov-mini" data-ov-batches="all">全选</button>
                <button type="button" class="ov-mini" data-ov-batches="none">清空</button>
              </div>
              <div class="ov-orders-list" id="ov-batches-list"></div>
            </div>
          </div>
          <div class="ov-stations" id="ov-stations">
            <button type="button" class="ov-station-btn active" data-ov-station="">全部</button>
            ${stationsFixed.map(s => `<button type="button" class="ov-station-btn" data-ov-station="${s}">${s}<span class="ov-station-sub">${names[s] || ''}</span></button>`).join('')}
          </div>
        </div>
        <div id="ov-info" class="ov-stats"></div>
        <div class="flow-chart-wrap"><div id="ov-chart" class="flow-chart" aria-label="总体排产方案时间轴"></div></div>
      </div>
      <div class="ov-tip" id="ov-tip" hidden></div>`;
  }

  function bind() {
    const fitPanel = panel => {
      const drop = panel.closest('.ov-drop');
      const rect = drop.getBoundingClientRect();
      panel.style.top = '';
      panel.style.bottom = '';
      panel.style.left = '';
      panel.style.right = '';
      const margin = 8;
      const below = window.innerHeight - rect.bottom - margin;
      const above = rect.top - margin;
      if (below < panel.offsetHeight && above > below) {
        panel.style.top = 'auto';
        panel.style.bottom = 'calc(100% + 6px)';
      }
      if (rect.left + panel.offsetWidth > window.innerWidth - margin) {
        panel.style.left = 'auto';
        panel.style.right = '0';
      }
    };
    const togglePanel = (toggle, panel, focus) => {
      const open = panel.hidden;
      panel.hidden = !open;
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open) {
        focus();
        fitPanel(panel);
      }
    };
    const orderToggle = host.querySelector('#ov-orders-toggle');
    const orderPanel = host.querySelector('#ov-orders-panel');
    const orderSearch = host.querySelector('#ov-orders-search');
    orderToggle.addEventListener('click', () => togglePanel(orderToggle, orderPanel, () => {
      orderQuery = ''; orderSearch.value = ''; renderOrderList(); orderSearch.focus();
    }));
    orderSearch.addEventListener('input', () => { orderQuery = orderSearch.value.trim(); renderOrderList(); });
    host.querySelector('#ov-orders-list').addEventListener('change', e => {
      const box = e.target.closest('input[type=checkbox]');
      if (!box) return;
      if (box.value === '__ALL__') selectedOrders.clear();
      else if (box.checked) selectedOrders.add(box.value);
      else selectedOrders.delete(box.value);
      refresh();
    });
    host.querySelectorAll('.ov-mini[data-ov-orders]').forEach(btn => {
      btn.addEventListener('click', () => {
        if (btn.dataset.ovOrders === 'all') selectedOrders.clear();
        else data.orders.forEach(o => selectedOrders.add(o));
        refresh();
      });
    });

    const batchToggle = host.querySelector('#ov-batches-toggle');
    const batchPanel = host.querySelector('#ov-batches-panel');
    const batchSearch = host.querySelector('#ov-batches-search');
    batchToggle.addEventListener('click', () => togglePanel(batchToggle, batchPanel, () => {
      batchQuery = ''; batchSearch.value = ''; renderBatchList(); batchSearch.focus();
    }));
    batchSearch.addEventListener('input', () => { batchQuery = batchSearch.value.trim(); renderBatchList(); });
    host.querySelector('#ov-batches-list').addEventListener('change', e => {
      const box = e.target.closest('input[type=checkbox]');
      if (!box) return;
      if (box.value === '__ALL__') selectedBatches.clear();
      else if (box.checked) selectedBatches.add(box.value);
      else selectedBatches.delete(box.value);
      refresh();
    });
    host.querySelectorAll('.ov-mini[data-ov-batches]').forEach(btn => {
      btn.addEventListener('click', () => {
        if (btn.dataset.ovBatches === 'all') selectedBatches.clear();
        else availableBatches().forEach(b => selectedBatches.add(b));
        refresh();
      });
    });

    const refresh = () => {
      syncBatchSelection();
      renderOrderList();
      renderBatchList();
      renderChart();
      renderInfo();
    };
    host.querySelectorAll('.ov-station-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        host.querySelectorAll('.ov-station-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        host.dataset.station = btn.dataset.ovStation;
        renderChart();
        renderInfo();
      });
    });

    const chart = host.querySelector('#ov-chart');
    const tip = host.querySelector('#ov-tip');
    chart.addEventListener('mouseover', e => {
      const seg = e.target.closest('.flow-segment');
      if (!seg) { tip.hidden = true; return; }
      const d = seg.dataset;
      tip.style.setProperty('--tip-color', d.color || '#137d78');
      tip.innerHTML = `<div class="ov-tip-title"><b>${esc(d.order)}</b>${d.wip === 'true' ? '<em>在制</em>' : ''}</div>
        <div class="ov-tip-row"><span>批次</span><b>${esc(d.batch)}</b></div>
        <div class="ov-tip-row"><span>优先级</span><b>${esc(d.priority === '' ? '—' : d.priority)}</b></div>
        <div class="ov-tip-row"><span>工站</span><b>${esc(d.station)}</b></div>
        <div class="ov-tip-row"><span>设备</span><b>${esc(d.machine)}</b></div>
        ${d.process ? `<div class="ov-tip-row"><span>工艺</span><b>${esc(d.process)}</b></div>` : ''}
        <div class="ov-tip-row"><span>时间</span><b>${dateTime.format(Number(d.start))} – ${dateTime.format(Number(d.end))}</b></div>`;
      tip.hidden = false;
      positionTip(tip, e);
    });
    chart.addEventListener('mousemove', e => { if (!tip.hidden) positionTip(tip, e); });
    chart.addEventListener('mouseleave', () => { tip.hidden = true; });
  }

  function positionTip(tip, e) {
    const pad = 14;
    let left = e.clientX + pad, top = e.clientY + pad;
    const rect = tip.getBoundingClientRect();
    if (left + rect.width > window.innerWidth - 8) left = e.clientX - pad - rect.width;
    if (top + rect.height > window.innerHeight - 8) top = e.clientY - pad - rect.height;
    tip.style.left = left + 'px';
    tip.style.top = top + 'px';
  }

  function render() {
    renderOrderList();
    renderBatchList();
    renderChart();
    renderInfo();
  }

  function buildOrderList() {
    const q = orderQuery.toLowerCase();
    const rows = data.orders
      .filter(o => !q || o.toLowerCase().includes(q))
      .map(o => `<label class="ov-opt" data-opt="${esc(o)}"><input type="checkbox" value="${esc(o)}" ${selectedOrders.has(o) ? 'checked' : ''}>${esc(o)}<span class="ov-opt-extra">${(data.orderBatches[o] || []).length} 批</span></label>`).join('');
    return `<label class="ov-opt ov-opt-all" data-opt=""><input id="ov-orders-all" type="checkbox" value="__ALL__" ${selectedOrders.size ? '' : 'checked'}>全部制造单</label><div class="ov-opt-sep"></div>${rows || '<p class="ov-empty">无匹配制造单</p>'}`;
  }

  function buildBatchList() {
    const q = batchQuery.toLowerCase();
    const visible = availableBatches();
    const owner = b => (orderBatchesOf(b) || []).join(' / ');
    const rows = visible
      .filter(b => !q || b.toLowerCase().includes(q))
      .map(b => `<label class="ov-opt" data-opt="${esc(b)}"><input type="checkbox" value="${esc(b)}" ${selectedBatches.has(b) ? 'checked' : ''}>${esc(b)}<span class="ov-opt-extra">${esc(owner(b))}</span></label>`).join('');
    return `<label class="ov-opt ov-opt-all" data-opt=""><input id="ov-batches-all" type="checkbox" value="__ALL__" ${selectedBatches.size ? '' : 'checked'}>全部批次</label><div class="ov-opt-sep"></div>${rows || '<p class="ov-empty">无匹配批次</p>'}`;
  }

  function orderBatchesOf(batch) {
    const found = [];
    for (const o of Object.keys(data.orderBatches)) if (data.orderBatches[o].includes(batch)) found.push(o);
    return found;
  }

  function renderOrderList() {
    const list = host.querySelector('#ov-orders-list');
    if (!list) return;
    list.innerHTML = buildOrderList();
    const label = host.querySelector('#ov-orders-label');
    if (label) label.textContent = orderLabel();
  }

  function renderBatchList() {
    const list = host.querySelector('#ov-batches-list');
    if (!list) return;
    list.innerHTML = buildBatchList();
    const label = host.querySelector('#ov-batches-label');
    if (label) label.textContent = batchLabel();
  }

  function renderInfo() {
    const info = host.querySelector('#ov-info');
    const station = host.dataset.station || '';
    const tasks = filtered();
    const machines = new Set(tasks.map(t => t.machine)).size;
    const spanText = tasks.length ? `${dateTime.format(minStart(tasks))} 至 ${dateTime.format(maxEnd(tasks))}` : '—';
    const prios = [...new Set(tasks.map(t => t.priority).filter(p => p != null))].sort((a, b) => a - b);
    info.innerHTML = tasks.length
      ? `<span><b>${tasks.length}</b> 道工序</span><span><b>${machines}</b> 台设备</span><span><b>${new Set(tasks.map(t => t.order)).size}</b> 个制造单</span><span><b>${new Set(tasks.map(t => t.batch)).size}</b> 个批次</span>${prios.length ? `<span>优先级 ${prios[0]} – ${prios[prios.length - 1]}</span>` : ''}<span>${station ? '仅 ' + station + ' 工站' : '全部工站'}</span><span>${spanText} · 北京时间</span>`
      : '<span class="ov-empty">当前筛选条件下没有排产工序。</span>';
  }

  function minStart(tasks) { return Math.min(...tasks.map(t => t.start)); }
  function maxEnd(tasks) { return Math.max(...tasks.map(t => t.end)); }

  function filtered() {
    const station = host.dataset.station || '';
    return data.tasks.filter(t => {
      if (station && t.station !== station) return false;
      if (selectedOrders.size && !selectedOrders.has(t.order)) return false;
      if (selectedBatches.size && !selectedBatches.has(t.batch)) return false;
      return true;
    });
  }

  function renderChart() {
    const chart = host.querySelector('#ov-chart');
    const tasks = filtered();
    if (!tasks.length) {
      chart.innerHTML = '<p class="flow-empty">当前筛选条件下没有排产工序，请调整制造单或工站筛选。</p>';
      return;
    }
    const start = minStart(tasks);
    const end = maxEnd(tasks);
    const span = Math.max(1, end - start);
    const position = time => (time - start) / span * 100;
    const ticks = Array.from({length: 5}, (_, i) => tickTime.format(start + span * i / 4));
    const byMachine = new Map();
    tasks.forEach(t => { if (!byMachine.has(t.machine)) byMachine.set(t.machine, []); byMachine.get(t.machine).push(t); });

    const machineStation = machine => byMachine.get(machine)[0].station;
    const machines = [...byMachine.keys()].sort((a, b) => {
      const sa = machineStation(a), sb = machineStation(b);
      const si = stationIndex(sa) - stationIndex(sb);
      if (si) return si;
      return a.localeCompare(b, 'zh-CN', {numeric: true});
    });

    chart.innerHTML = `<div class="flow-axis"><span>设备</span><div class="flow-ticks">${ticks.map(t => `<span>${t}</span>`).join('')}</div></div>
      ${machines.map(machine => {
        const jobs = byMachine.get(machine).sort((a, b) => a.start - b.start);
        const station = machineStation(machine);
        const lane = jobs.map((job, idx) => {
          const left = position(job.start);
          const right = position(job.end);
          const previous = idx ? position(jobs[idx - 1].end) : 0;
          const wait = idx > 0 && left > previous ? `<i class="flow-wait" style="--left:${previous}%;--width:${left - previous}%"></i>` : '';
          const color = batchColor(job);
          return `${wait}<i class="flow-segment ${job.wip ? 'wip' : ''}" style="--left:${left}%;--width:${Math.max(0.6, right - left)}%;background:${color}"
            data-order="${esc(job.order)}" data-batch="${esc(job.batch)}" data-priority="${esc(job.priority ?? '')}"
            data-station="${esc(job.station)}" data-machine="${esc(job.machine)}" data-process="${esc(job.process)}"
            data-start="${job.start}" data-end="${job.end}" data-wip="${job.wip}" data-color="${color}"></i>`;
        }).join('');
        return `<div class="flow-lane"><div class="flow-station-name ov-device"><b>${esc(machine)}</b><span>${names[station] || esc(station)}</span></div><div class="flow-track">${lane}</div></div>`;
      }).join('')}
      <div class="ov-tip-note">悬停工序查看制造单·批次·优先级等详情</div>`;
  }

  function stop() {
    if (!host || !host.isConnected) return;
    host.querySelectorAll('.ov-drop-panel').forEach(p => { p.hidden = true; });
    const tip = host.querySelector('#ov-tip');
    if (tip) tip.hidden = true;
  }

  return {mount, stop};
})();