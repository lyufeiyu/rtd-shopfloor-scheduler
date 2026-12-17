/* 交互式甘特图组件 (M4 升级版)
 * 支持：
 * 1. 资源视图（按机台）与制造单视图（按流转）切换
 * 2. 鼠标拖拽任务块跨机台/时间微调并即时重排
 * 3. 关键路径高亮与 SVG 跨工站流转箭头串联
 * 4. 零延迟自定义悬浮提示框 + 点击在制 WIP 块提交延迟异常
 */
window.ApsGantt = (function () {
  function parseTs(iso) {
    return new Date(iso).getTime();
  }

  function fmtHour(ms) {
    const d = new Date(ms);
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const hh = String(d.getHours()).padStart(2, '0');
    const mi = String(d.getMinutes()).padStart(2, '0');
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  function toLocalIso(ms) {
    const d = new Date(ms);
    const pad = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  function render(container, opts) {
    const {
      dataset,
      plan,
      state,
      onFilterChange,
      onTaskClick,
      onTaskDrop,
      onWipClick,
    } = opts;

    const viewMode = state.ganttMode || 'resource';
    const zoomPxPerHour = state.ganttZoom || 22;
    const stationFilter = state.ganttStation || 'ALL';
    const pkgFilter = state.ganttPackage || 'ALL';
    const dbProcFilter = state.ganttDbProc || 'ALL';
    const wbProcFilter = state.ganttWbProc || 'ALL';
    const searchQ = (state.ganttQuery || '').trim().toUpperCase();
    const highlightLot = state.ganttHighlightLot || null;

    const snapMs = parseTs(dataset.snapshot);
    const allTasks = plan.tasks || [];
    const wipList = dataset.wip || [];
    const routings = dataset.routings || {};

    let minMs = snapMs - 2 * 3600 * 1000;
    let maxMs = snapMs + 48 * 3600 * 1000;
    allTasks.forEach(t => {
      const s = parseTs(t.start_time);
      const e = parseTs(t.end_time);
      if (s < minMs) minMs = s;
      if (e > maxMs) maxMs = e;
    });
    maxMs += 4 * 3600 * 1000;

    const totalHours = Math.max(24, Math.ceil((maxMs - minMs) / 3600000));
    const trackWidth = Math.round(totalHours * zoomPxPerHour);

    const filteredTasks = allTasks.filter(t => {
      if (stationFilter !== 'ALL' && t.station !== stationFilter) return false;
      if (pkgFilter !== 'ALL' && t.package !== pkgFilter) return false;
      // 工艺按批次维度过滤：选中某工艺后，该批次所有工站任务均保留（仅核对批次属性，不限工站）
      if (dbProcFilter !== 'ALL' && t.db_process !== dbProcFilter) return false;
      if (wbProcFilter !== 'ALL' && t.wb_process !== wbProcFilter) return false;
      if (searchQ && !t.order_code.toUpperCase().includes(searchQ) && !t.lot_id.toUpperCase().includes(searchQ) && !t.machine.toUpperCase().includes(searchQ)) {
        return false;
      }
      return true;
    });

    // 关键路径默认候选：逾期最严重或最晚完工的批次
    const criticalLot = (() => {
      const late = (plan.order_delivery || []).filter(o => !o.on_time).sort((a, b) => b.delay_hours - a.delay_hours);
      if (late.length && late[0].lots && late[0].lots.length) return late[0].lots[0].lot_id;
      const sorted = [...allTasks].sort((a, b) => parseTs(b.end_time) - parseTs(a.end_time));
      return sorted[0] ? sorted[0].lot_id : null;
    })();

    let rows = [];
    if (viewMode === 'resource') {
      const machines = (dataset.machines || []).filter(m => {
        if (stationFilter !== 'ALL' && m.station !== stationFilter) return false;
        if ((dbProcFilter !== 'ALL' || wbProcFilter !== 'ALL') && !filteredTasks.some(t => t.machine === m.id)) return false;
        if (searchQ) {
          const hasMatch = filteredTasks.some(t => t.machine === m.id) || m.id.toUpperCase().includes(searchQ);
          if (!hasMatch) return false;
        }
        return true;
      });
      rows = machines.map(m => ({
        key: m.id,
        station: m.station,
        label: m.id,
        sub: m.station + (m.status === '停机' ? ' · 故障中' : m.status === '锁定' ? ' · 锁定' : ''),
        isDown: m.status === '停机' || m.status === '锁定',
        tasks: filteredTasks.filter(t => t.machine === m.id),
        wips: wipList.filter(w => w.machine === m.id),
        pms: m.pm_windows || [],
      }));
    } else {
      const orders = (dataset.orders || []).filter(o => {
        if (pkgFilter !== 'ALL' && o.package !== pkgFilter) return false;
        if ((dbProcFilter !== 'ALL' || wbProcFilter !== 'ALL') && !filteredTasks.some(t => t.order_code === o.order_code)) return false;
        if (searchQ && !o.order_code.toUpperCase().includes(searchQ)) return false;
        return true;
      });
      const delivMap = new Map((plan.order_delivery || []).map(d => [d.order_code, d]));
      rows = orders.map(o => {
        const d = delivMap.get(o.order_code);
        return {
          key: o.order_code,
          station: '',
          label: o.order_code,
          sub: `${o.package}${d && !d.on_time ? ' · 逾期' : ''}`,
          isLate: d && !d.on_time,
          tasks: filteredTasks.filter(t => t.order_code === o.order_code),
          wips: [],
          pms: [],
        };
      });
    }

    const stations = ['ALL', 'DB', 'WB', 'MD', 'OVEN', 'TP', 'CP', 'TS'];
    const packages = ['ALL', ...Object.keys(routings)];
    // 工艺筛选：固晶工艺（单芯/双芯）+ 焊线工艺（焊线1~6）两个独立下拉，仅列出数据中实际存在的工艺
    const dbProcList = ['单芯工艺', '双芯工艺'];
    const wbProcList = ['焊线1', '焊线2', '焊线3', '焊线4', '焊线5', '焊线6'];
    const dbProcSet = new Set();
    const wbProcSet = new Set();
    allTasks.forEach(t => {
      if (t.db_process) dbProcSet.add(t.db_process);
      if (t.wb_process) wbProcSet.add(t.wb_process);
    });
    const dbProcs = ['ALL', ...dbProcList.filter(p => dbProcSet.has(p)), ...[...dbProcSet].filter(p => !dbProcList.includes(p))];
    const wbProcs = ['ALL', ...wbProcList.filter(p => wbProcSet.has(p)), ...[...wbProcSet].filter(p => !wbProcList.includes(p))];
    const tickStepHours = zoomPxPerHour >= 28 ? 4 : zoomPxPerHour >= 16 ? 6 : 12;
    const ticksHtml = [];
    for (let h = 0; h <= totalHours; h += tickStepHours) {
      const left = Math.round(h * zoomPxPerHour);
      ticksHtml.push(`<div class="gantt-tick" style="left:${left}px">${fmtHour(minMs + h * 3600000)}</div>`);
    }

    // 计算 SVG 链路箭头坐标（针对当前高亮的 highlightLot）
    const rowIndexMap = new Map(rows.map((r, i) => [r.key, i]));
    const rowHeight = 44;
    let svgArrowsHtml = '';
    if (highlightLot) {
      const chain = allTasks
        .filter(t => t.lot_id === highlightLot)
        .sort((a, b) => parseTs(a.start_time) - parseTs(b.start_time));
      const pts = [];
      chain.forEach(t => {
        const rKey = viewMode === 'resource' ? t.machine : t.order_code;
        const rIdx = rowIndexMap.get(rKey);
        if (rIdx === undefined) return;
        const sMs = parseTs(t.setup_end_time || t.start_time);
        const eMs = parseTs(t.end_time);
        const x1 = ((sMs - minMs) / 3600000) * zoomPxPerHour;
        const x2 = Math.max(x1 + 14, ((eMs - minMs) / 3600000) * zoomPxPerHour);
        const y = rIdx * rowHeight + rowHeight / 2;
        pts.push({ x1, x2, y });
      });
      const paths = [];
      for (let i = 0; i < pts.length - 1; i++) {
        const a = pts[i];
        const b = pts[i + 1];
        const midX = (a.x2 + b.x1) / 2;
        paths.push(`<path d="M ${a.x2} ${a.y} C ${midX} ${a.y}, ${midX} ${b.y}, ${b.x1} ${b.y}" fill="none" stroke="#e04f3e" stroke-width="2" stroke-dasharray="4 2" marker-end="url(#gantt-arrow)" />`);
      }
      if (paths.length) {
        svgArrowsHtml = `
          <svg class="gantt-links-svg" width="${trackWidth}" height="${rows.length * rowHeight}">
            <defs>
              <marker id="gantt-arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto">
                <path d="M0,0 L0,6 L7,3 z" fill="#e04f3e" />
              </marker>
            </defs>
            ${paths.join('')}
          </svg>
        `;
      }
    }

    const rowsHtml = rows.map(r => {
      const wipHtml = r.wips.map(w => {
        const s = Math.max(minMs, parseTs(w.start_time));
        const e = Math.min(maxMs, parseTs(w.end_time));
        const left = ((s - minMs) / 3600000) * zoomPxPerHour;
        const width = Math.max(18, ((e - s) / 3600000) * zoomPxPerHour);
        const tip = `在制 WIP：${w.lot_id}|封装：${w.package}|数量：${Number(w.qty).toLocaleString()} 只|预计完工：${w.end_time.replace('T', ' ')}|点击可提交在制突发延迟`;
        return `<div class="gantt-wip" data-wip-lot="${w.lot_id}" style="left:${left}px;width:${width}px" data-tip="${tip}">${w.lot_id}</div>`;
      }).join('');

      const pmHtml = r.pms.map(pm => {
        const s = Math.max(minMs, parseTs(pm.start));
        const e = Math.min(maxMs, parseTs(pm.end));
        const left = ((s - minMs) / 3600000) * zoomPxPerHour;
        const width = Math.max(16, ((e - s) / 3600000) * zoomPxPerHour);
        const tip = `${pm.reason}|${pm.start.replace('T', ' ')} ~ ${pm.end.replace('T', ' ')}`;
        return `<div class="gantt-pm" style="left:${left}px;width:${width}px" data-tip="${tip}">${pm.reason}</div>`;
      }).join('');

      const barsHtml = r.tasks.map(t => {
        const sMs = parseTs(t.start_time);
        const setupEndMs = parseTs(t.setup_end_time || t.start_time);
        const eMs = parseTs(t.end_time);
        const pkgColor = (routings[t.package] && routings[t.package].color) || '#087f83';

        let setupBlock = '';
        if (t.setup_minutes > 0) {
          const sLeft = ((sMs - minMs) / 3600000) * zoomPxPerHour;
          const sWidth = Math.max(4, ((setupEndMs - sMs) / 3600000) * zoomPxPerHour);
          const stip = `换型换模：${t.setup_minutes} 分钟|批次：${t.lot_id} (${t.package})`;
          setupBlock = `<div class="gantt-setup" style="left:${sLeft}px;width:${sWidth}px" data-tip="${stip}"></div>`;
        }

        const pLeft = ((setupEndMs - minMs) / 3600000) * zoomPxPerHour;
        const pWidth = Math.max(14, ((eMs - setupEndMs) / 3600000) * zoomPxPerHour);
        const text = viewMode === 'resource'
          ? `${t.pinned ? '📌 ' : ''}${t.lot_id}`
          : `${t.pinned ? '📌 ' : ''}${t.station} · ${t.machine}`;
        const tip = `${t.lot_id} (${t.package}${t.process_spec && t.process_spec !== t.package ? ' · ' + t.process_spec : ''})|工站机台：${t.station} · ${t.machine}|数量：${Number(t.qty).toLocaleString()} 只|时间：${t.start_time.replace('T', ' ')} ~ ${t.end_time.replace('T', ' ')}|加工 ${t.process_minutes} 分钟${t.setup_minutes ? ` · 换型 ${t.setup_minutes} 分钟` : ''}|提示：可拖拽调整机台/时间，点击查看详情`;

        const hlCls = highlightLot ? (t.lot_id === highlightLot ? 'highlighted' : 'dimmed') : '';
        return `${setupBlock}<div class="gantt-bar ${t.pinned ? 'pinned' : ''} ${hlCls}" data-task-id="${t.task_id}" data-lot-id="${t.lot_id}" data-station="${t.station}" data-tip="${tip}" style="left:${pLeft}px;width:${pWidth}px;background:${pkgColor}">${text}</div>`;
      }).join('');

      const badge = r.isDown
        ? `<span class="badge badge-red">故障中</span>`
        : r.isLate
          ? `<span class="badge badge-red">逾期</span>`
          : `<span style="font-size:11px;color:#7c8f98;font-weight:500">${r.sub}</span>`;

      return `<div class="gantt-row" data-row-key="${r.key}" data-row-station="${r.station}" data-row-down="${r.isDown ? '1' : '0'}">
        <div class="gantt-label-col">
          <span>${r.label}</span>
          ${badge}
        </div>
        <div class="gantt-track" style="width:${trackWidth}px;background-size:${tickStepHours * zoomPxPerHour}px 100%">
          ${pmHtml}${wipHtml}${barsHtml}
        </div>
      </div>`;
    }).join('');

    container.innerHTML = `
      <div class="card">
        <div class="gantt-toolbar">
          <div class="gantt-controls">
            <div class="segmented">
              <button type="button" data-gmode="resource" class="${viewMode === 'resource' ? 'active' : ''}">资源视图（按机台）</button>
              <button type="button" data-gmode="order" class="${viewMode === 'order' ? 'active' : ''}">制造单视图（按流转）</button>
            </div>
            <select id="gantt-station-sel">
              ${stations.map(s => `<option value="${s}" ${s === stationFilter ? 'selected' : ''}>${s === 'ALL' ? '全部工站' : s}</option>`).join('')}
            </select>
            <select id="gantt-pkg-sel">
              ${packages.map(p => `<option value="${p}" ${p === pkgFilter ? 'selected' : ''}>${p === 'ALL' ? '全部封装' : p}</option>`).join('')}
            </select>
            <select id="gantt-db-proc-sel">
              ${dbProcs.map(p => `<option value="${p}" ${p === dbProcFilter ? 'selected' : ''}>${p === 'ALL' ? '全部固晶工艺' : p}</option>`).join('')}
            </select>
            <select id="gantt-wb-proc-sel">
              ${wbProcs.map(p => `<option value="${p}" ${p === wbProcFilter ? 'selected' : ''}>${p === 'ALL' ? '全部焊线工艺' : p}</option>`).join('')}
            </select>
            <input id="gantt-search-inp" type="search" placeholder="搜索订单/批次/机台…" value="${state.ganttQuery || ''}">
            <div class="segmented">
              <button type="button" data-gzoom="14" class="${zoomPxPerHour === 14 ? 'active' : ''}">总览</button>
              <button type="button" data-gzoom="22" class="${zoomPxPerHour === 22 ? 'active' : ''}">标准</button>
              <button type="button" data-gzoom="36" class="${zoomPxPerHour === 36 ? 'active' : ''}">精细</button>
            </div>
            <button type="button" class="btn btn-sm ${highlightLot ? 'btn-primary' : 'btn-outline'}" id="btn-toggle-critical">
              ${highlightLot ? `✕ 取消链路 (${highlightLot})` : '⚡ 关键路径箭头串联'}
            </button>
          </div>
          <div class="gantt-legend">
            ${Object.entries(routings).map(([k, v]) => `<span class="legend-item"><i class="legend-swatch" style="background:${v.color}"></i>${k}</span>`).join('')}
            <span class="legend-item"><i class="legend-swatch" style="background:#e59a3a"></i>换型换模</span>
            <span class="legend-item"><i class="legend-swatch" style="background:#b8c7ce"></i>在制 WIP</span>
            <span class="legend-item"><i class="legend-swatch" style="background:rgba(184,70,60,0.35);border:1px dashed #b8463c"></i>计划保养</span>
          </div>
        </div>
        <div class="gantt-viewport">
          <div class="gantt-header-row">
            <div class="gantt-label-col">${viewMode === 'resource' ? '工站 / 机台' : '制造单号 / 封装'}</div>
            <div class="gantt-timeline-head" style="width:${trackWidth}px">${ticksHtml.join('')}</div>
          </div>
          <div class="gantt-rows-wrap">
            ${svgArrowsHtml}
            ${rowsHtml || '<div class="card-body" style="color:var(--muted)">当前筛选条件下暂无甘特图数据。</div>'}
          </div>
        </div>
      </div>
    `;

    container.querySelectorAll('[data-gmode]').forEach(btn => {
      btn.addEventListener('click', () => onFilterChange({ ganttMode: btn.dataset.gmode }));
    });
    container.querySelectorAll('[data-gzoom]').forEach(btn => {
      btn.addEventListener('click', () => onFilterChange({ ganttZoom: Number(btn.dataset.gzoom) }));
    });
    container.querySelector('#gantt-station-sel').addEventListener('change', e => {
      onFilterChange({ ganttStation: e.target.value });
    });
    container.querySelector('#gantt-pkg-sel').addEventListener('change', e => {
      onFilterChange({ ganttPackage: e.target.value });
    });
    container.querySelector('#gantt-db-proc-sel').addEventListener('change', e => {
      onFilterChange({ ganttDbProc: e.target.value });
    });
    container.querySelector('#gantt-wb-proc-sel').addEventListener('change', e => {
      onFilterChange({ ganttWbProc: e.target.value });
    });
    let searchDebounceTimer = null;
    const searchInp = container.querySelector('#gantt-search-inp');
    searchInp.addEventListener('input', e => {
      clearTimeout(searchDebounceTimer);
      const val = e.target.value;
      state.ganttQuery = val; // 立即同步，避免防抖期间切其他筛选器导致输入丢失
      searchDebounceTimer = setTimeout(() => {
        const cur = document.getElementById('gantt-search-inp');
        const keepFocus = cur && document.activeElement === cur;
        onFilterChange({ ganttQuery: val });
        // 全量重渲染销毁旧输入框后，把焦点与光标恢复到新输入框
        requestAnimationFrame(() => {
          const inp = document.getElementById('gantt-search-inp');
          if (inp && keepFocus) {
            inp.focus();
            const len = inp.value.length;
            try { inp.setSelectionRange(len, len); } catch (err) { /* noop */ }
          }
        });
      }, 300);
    });
    container.querySelector('#btn-toggle-critical').addEventListener('click', () => {
      onFilterChange({ ganttHighlightLot: highlightLot ? null : criticalLot });
    });

    container.querySelectorAll('.gantt-wip').forEach(wipEl => {
      wipEl.addEventListener('click', () => {
        if (onWipClick) onWipClick(wipEl.dataset.wipLot);
      });
    });

    // 零延迟自定义悬浮提示框
    let tipEl = document.getElementById('gantt-tooltip');
    if (!tipEl) {
      tipEl = document.createElement('div');
      tipEl.id = 'gantt-tooltip';
      tipEl.className = 'gantt-tooltip';
      tipEl.hidden = true;
      document.body.appendChild(tipEl);
    }
    const viewport = container.querySelector('.gantt-viewport');
    const positionTip = e => {
      const pad = 14;
      const w = tipEl.offsetWidth || 220;
      const h = tipEl.offsetHeight || 80;
      const x = (e.clientX + pad + w > window.innerWidth) ? (e.clientX - w - pad) : (e.clientX + pad);
      const y = (e.clientY + pad + h > window.innerHeight) ? (e.clientY - h - pad) : (e.clientY + pad);
      tipEl.style.left = `${Math.max(8, x)}px`;
      tipEl.style.top = `${Math.max(8, y)}px`;
    };
    viewport.addEventListener('mouseover', e => {
      const target = e.target.closest('[data-tip]');
      if (!target) {
        tipEl.hidden = true;
        return;
      }
      const lines = target.dataset.tip.split('|');
      tipEl.innerHTML = lines.map((line, i) => i === 0 ? `<div style="font-weight:700;color:#53d5c5;margin-bottom:2px">${line}</div>` : `<div>${line}</div>`).join('');
      tipEl.hidden = false;
      positionTip(e);
    });
    viewport.addEventListener('mousemove', e => {
      if (!tipEl.hidden) positionTip(e);
    });
    viewport.addEventListener('mouseleave', () => { tipEl.hidden = true; });

    // 鼠标拖拽调整任务机台与时间（资源视图）
    let dragState = null;

    const onMouseMove = e => {
      if (!dragState) return;
      const dx = e.clientX - dragState.startX;
      const dy = e.clientY - dragState.startY;
      if (!dragState.moved && Math.hypot(dx, dy) < 6) return;
      if (!dragState.moved) {
        dragState.moved = true;
        tipEl.hidden = true;
        if (window.getSelection) window.getSelection().removeAllRanges();

        const rect = dragState.bar.getBoundingClientRect();
        dragState.grabOffsetX = e.clientX - rect.left;
        dragState.grabOffsetY = e.clientY - rect.top;

        const floatBar = document.createElement('div');
        floatBar.className = 'gantt-bar-floating';
        floatBar.style.width = `${rect.width}px`;
        floatBar.style.background = dragState.bar.style.background || '#087f83';
        floatBar.textContent = dragState.bar.textContent;
        document.body.appendChild(floatBar);
        dragState.floatBar = floatBar;

        const ghost = document.createElement('div');
        ghost.className = 'gantt-drag-ghost';
        document.body.appendChild(ghost);
        dragState.ghost = ghost;

        dragState.bar.style.opacity = '0.25';
        if (viewMode === 'resource') {
          container.querySelectorAll('.gantt-row').forEach(row => {
            const valid = row.dataset.rowStation === dragState.task.station && row.dataset.rowDown !== '1';
            row.classList.add(valid ? 'drop-valid' : 'drop-invalid');
          });
        }
      }

      const newLeft = Math.max(0, dragState.origLeft + dx);
      const newStartMs = minMs + (newLeft / zoomPxPerHour) * 3600000;
      dragState.newStartIso = toLocalIso(Math.max(snapMs, newStartMs));

      const elemBelow = document.elementFromPoint(e.clientX, e.clientY);
      const targetRow = elemBelow && elemBelow.closest('.gantt-row');
      if (viewMode === 'resource' && targetRow && targetRow.dataset.rowStation === dragState.task.station && targetRow.dataset.rowDown !== '1') {
        dragState.targetMachine = targetRow.dataset.rowKey;
      }

      dragState.floatBar.style.left = `${e.clientX - dragState.grabOffsetX}px`;
      dragState.floatBar.style.top = `${e.clientY - dragState.grabOffsetY}px`;

      dragState.ghost.style.left = `${e.clientX - dragState.grabOffsetX}px`;
      dragState.ghost.style.top = `${e.clientY - dragState.grabOffsetY + 36}px`;
      dragState.ghost.textContent = viewMode === 'resource'
        ? `松手改派至 ${dragState.targetMachine} · ${dragState.newStartIso.replace('T', ' ')}`
        : `松手调整至 ${dragState.newStartIso.replace('T', ' ')}`;
    };

    const onMouseUp = () => {
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
      if (!dragState) return;
      const ds = dragState;
      dragState = null;
      ds.bar.style.opacity = '';
      if (ds.floatBar) ds.floatBar.remove();
      if (ds.ghost) ds.ghost.remove();
      container.querySelectorAll('.gantt-row').forEach(row => {
        row.classList.remove('drop-valid', 'drop-invalid');
      });
      if (!ds.moved) {
        onTaskClick(ds.task.task_id);
        return;
      }
      if (onTaskDrop) {
        onTaskDrop(ds.task, ds.targetMachine, ds.newStartIso);
      }
    };

    container.querySelectorAll('.gantt-bar').forEach(bar => {
      bar.addEventListener('mousedown', e => {
        if (e.button !== 0) return;
        e.preventDefault();
        const task = allTasks.find(t => t.task_id === bar.dataset.taskId);
        if (!task) return;
        dragState = {
          task,
          bar,
          startX: e.clientX,
          startY: e.clientY,
          grabOffsetX: 12,
          grabOffsetY: 15,
          moved: false,
          origLeft: parseFloat(bar.style.left) || 0,
          floatBar: null,
          ghost: null,
          targetMachine: task.machine,
          newStartIso: task.start_time,
        };
        document.addEventListener('mousemove', onMouseMove);
        document.addEventListener('mouseup', onMouseUp);
      });
    });

    // 右键任务条：复制批次号
    container.querySelectorAll('.gantt-bar').forEach(bar => {
      bar.addEventListener('contextmenu', e => {
        e.preventDefault();
        const task = allTasks.find(t => t.task_id === bar.dataset.taskId);
        if (!task) return;
        const clipText = task.lot_id;
        const showCopied = ok => {
          tipEl.innerHTML = `<div style="font-weight:700;color:#53d5c5;margin-bottom:2px">${ok ? '已复制' : '复制失败，请手动复制'}：${clipText}</div>`;
          tipEl.hidden = false;
          positionTip(e);
          clearTimeout(tipEl._hideTimer);
          tipEl._hideTimer = setTimeout(() => { tipEl.hidden = true; }, 1600);
        };
        const legacyCopy = () => {
          try {
            const ta = document.createElement('textarea');
            ta.value = clipText;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            const ok = document.execCommand('copy');
            ta.remove();
            showCopied(ok);
          } catch (err) {
            showCopied(false);
          }
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(clipText).then(() => showCopied(true)).catch(legacyCopy);
        } else {
          legacyCopy();
        }
      });
    });
  }

  return { render };
})();