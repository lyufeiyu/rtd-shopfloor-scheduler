/* RTD · APS v2 企业级左侧边栏工作台主控逻辑 */
(function () {
  const VIEW_META = {
    dashboard: { eyebrow: 'OPERATIONS / 排产调度中心', title: '总览工作台' },
    gantt: { eyebrow: 'VISUALIZATION / 交互式甘特图', title: '交互式甘特图' },
    compare: { eyebrow: 'SIMULATION / WHAT-IF 模拟', title: 'What-If 多方案对比' },
    exceptions: { eyebrow: 'EXCEPTIONS / 异常中心', title: '异常汇总与设备改进报表' },
    deviation: { eyebrow: 'EXECUTION / 计划与实绩', title: '计划与实际执行偏差看板' },
    orders: { eyebrow: 'MASTER DATA / 工艺与订单', title: '工艺路线与订单交期' },
    machines: { eyebrow: 'RESOURCES / 设备台账', title: '设备台账（按工站）' },
    setup: { eyebrow: 'CONSTRAINTS / 换型规则', title: '封装切换换型矩阵' },
    sandbox: { eyebrow: 'INTEGRATION / 模拟沙箱与接口', title: '模拟沙箱与 MES 接入' },
    plans: { eyebrow: 'ARCHIVE / 方案归档与导出', title: '排产方案与导出' },
  };

  const STRATEGIES = [
    { id: 'balanced', name: '综合均衡优化', desc: '兼顾交期达成、换型时间与设备负载均衡' },
    { id: 'edd', name: '交期优先 (EDD)', desc: '急单与临近交期批次绝对优先，全力保 OTD' },
    { id: 'min_setup', name: '最少换型优先', desc: '同机台聚合相同封装规格，大幅压缩换模耗时' },
    { id: 'bottleneck', name: '瓶颈工站保护', desc: '围绕 WB / TS 等高负载瓶颈站优先调度' },
  ];

  const state = {
    view: 'dashboard',
    dataset: null,
    currentPlan: null,
    savedPlans: [],
    scenarios: [],
    mesConfig: null,
    impact: null,
    selectedStrategy: 'balanced',
    pinnedTaskIds: new Set(),
    manualOverrides: {},
    compareA: null,
    compareB: null,
    compareResult: null,
    ganttMode: 'resource',
    ganttZoom: 22,
    ganttStation: 'ALL',
    ganttPackage: 'ALL',
    ganttDbProc: 'ALL',
    ganttWbProc: 'ALL',
    ganttQuery: '',
    ganttHighlightLot: null,
    machineStationFilter: 'ALL',
    exceptionPeriod: 'month',
    canUndo: false,
    chatHistory: [],
    expandedOrders: new Set(),
  };

  const $ = id => document.getElementById(id);

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
      ...opts,
    });
    const data = await res.json();
    if (!res.ok) throw new Error((data.error && data.error.message) || '请求失败');
    return data;
  }

  function showToast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.hidden = false;
    clearTimeout(el._t);
    el._t = setTimeout(() => { el.hidden = true; }, 3000);
  }

  function setBusy(busy, title = '正在进行有限产能排产计算…') {
    ['btn-quick-run', 'btn-rush-modal', 'btn-down-modal', 'btn-wip-delay-modal'].forEach(id => {
      const btn = $(id);
      if (btn) btn.disabled = busy;
    });
    const ov = $('busy-overlay');
    if (ov) {
      ov.hidden = !busy;
      if (busy && $('busy-title')) $('busy-title').textContent = title;
    }
  }

  function updateHeaderAndSidebar() {
    const meta = VIEW_META[state.view] || VIEW_META.dashboard;
    $('topbar-eyebrow').textContent = meta.eyebrow;
    $('topbar-title').textContent = meta.title;
    document.querySelectorAll('.nav-item').forEach(el => {
      el.classList.toggle('active', el.dataset.view === state.view);
    });
    if (state.dataset) {
      $('scenario-name-label').textContent = state.dataset.scenario_name || '当前数据集';
      $('sidebar-snapshot').textContent = `快照：${state.dataset.snapshot.replace('T', ' ')}`;
      $('sidebar-source-title').textContent = state.mesConfig && state.mesConfig.mode === 'mes'
        ? 'MES 接口（预留模式）'
        : '本地模拟沙箱';
    }
    const undoBtn = $('btn-undo-plan');
    if (undoBtn) undoBtn.hidden = !state.canUndo;
    renderImpactBanner();
  }

  function renderImpactBanner() {
    const box = $('impact-banner');
    if (!state.impact || !state.impact.has_baseline) {
      box.hidden = true;
      return;
    }
    const imp = state.impact;
    const deltaSign = imp.otd_delta > 0 ? '+' : '';
    const delayedCount = (imp.delayed_orders || []).length;
    const taskCount = (imp.affected_tasks || []).length;
    box.hidden = false;
    box.innerHTML = `
      <div>
        <strong style="font-size:14px;color:var(--ink)">异常/调整影响范围评估：${imp.event_title}</strong>
        <div style="font-size:12px;color:var(--muted);margin-top:4px">
          准交率 OTD 变化：<strong>${imp.prev_otd}% → ${imp.new_otd}% (${deltaSign}${imp.otd_delta}%)</strong>
          · 总完工时长变化：<strong>${imp.makespan_delta >= 0 ? '+' : ''}${imp.makespan_delta}h</strong>
          · 受推迟订单：<strong>${delayedCount} 单</strong>
          · 联动变更工序：<strong>${taskCount} 个环节</strong>
        </div>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        ${state.canUndo ? '<button class="btn btn-sm btn-outline" id="btn-undo-from-impact">↶ 撤销调整并回退</button>' : ''}
        <button class="btn btn-sm btn-primary" id="btn-open-impact-detail">查看受影响环节明细</button>
        <button class="btn btn-sm btn-outline" id="btn-view-gantt-impact">在甘特图查看</button>
        <button class="btn btn-sm btn-ghost" id="btn-close-impact">关闭提示</button>
      </div>
    `;
    const undoImpactBtn = box.querySelector('#btn-undo-from-impact');
    if (undoImpactBtn) undoImpactBtn.onclick = undoLastChange;
    box.querySelector('#btn-open-impact-detail').onclick = openImpactModal;
    box.querySelector('#btn-close-impact').onclick = () => { state.impact = null; renderImpactBanner(); };
    box.querySelector('#btn-view-gantt-impact').onclick = () => { state.view = 'gantt'; render(); };
  }

  function openImpactModal() {
    const imp = state.impact;
    if (!imp) return;
    const delayed = imp.delayed_orders || [];
    const improved = imp.improved_orders || [];
    const tasks = imp.affected_tasks || [];
    $('modal-backdrop').hidden = false;
    $('modal-card').style.width = 'min(780px, 96vw)';
    $('modal-card').innerHTML = `
      <div class="card-head">
        <div>
          <h2>影响范围分析：${imp.event_title}</h2>
          <small>展示本次调整或插单对后续制造单交期及各工序排队机台/时间的联动影响</small>
        </div>
        <button class="btn btn-sm btn-outline" id="imp-close">✕</button>
      </div>
      <div class="card-body" style="max-height:72vh;overflow-y:auto">
        <h3 style="margin:0 0 10px;font-size:14px">1. 受推迟制造单 (${delayed.length} 单)</h3>
        ${delayed.length === 0
          ? '<p style="font-size:13px;color:var(--green);margin:0 0 16px">✓ 无制造单交期被推迟。</p>'
          : `<div class="table-wrap" style="margin-bottom:18px"><table>
              <thead><tr><th>制造单号</th><th>封装</th><th>原预计完工</th><th>调整后完工</th><th>推迟</th><th>交期状态</th></tr></thead>
              <tbody>
                ${delayed.map(o => `
                  <tr>
                    <td><strong>${o.order_code}</strong></td>
                    <td>${o.package}</td>
                    <td>${(o.prev_finish || '-').replace('T', ' ')}</td>
                    <td>${o.new_finish.replace('T', ' ')}</td>
                    <td><span class="badge badge-amber">+${o.delta_hours}h</span></td>
                    <td>${{
                      'remains_on_time': '<span class="badge badge-green">仍按期</span>',
                      'remains_late': '<span class="badge badge-gray">原逾期</span>',
                      'became_late': '<span class="badge badge-red">转为逾期</span>',
                      'became_on_time': '<span class="badge badge-teal">转为按期</span>'
                    }[o.status] || '<span class="badge badge-gray">—</span>'}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table></div>`}
        <h3 style="margin:0 0 10px;font-size:14px">2. 提前完成制造单 (${improved.length} 单)</h3>
        ${improved.length === 0
          ? '<p style="font-size:13px;color:var(--muted);margin:0 0 16px">✓ 无制造单交期提前。</p>'
          : `<div class="table-wrap" style="margin-bottom:18px"><table>
              <thead><tr><th>制造单号</th><th>封装</th><th>原预计完工</th><th>调整后完工</th><th>提前</th><th>交期状态</th></tr></thead>
              <tbody>
                ${improved.map(o => `
                  <tr>
                    <td><strong>${o.order_code}</strong></td>
                    <td>${o.package}</td>
                    <td>${(o.prev_finish || '-').replace('T', ' ')}</td>
                    <td>${o.new_finish.replace('T', ' ')}</td>
                    <td><span class="badge badge-green">${o.delta_hours}h</span></td>
                    <td>${{
                      'remains_late': '<span class="badge badge-gray">原逾期</span>',
                      'remains_on_time': '<span class="badge badge-green">仍按期</span>',
                      'became_late': '<span class="badge badge-red">转为逾期</span>',
                      'became_on_time': '<span class="badge badge-teal">转为按期</span>'
                    }[o.status] || '<span class="badge badge-gray">—</span>'}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table></div>`}
        <h3 style="margin:0 0 10px;font-size:14px">3. 受影响后续工序环节 (${tasks.length} 个)</h3>
        ${tasks.length === 0
          ? '<p style="font-size:13px;color:var(--muted);margin:0">未检测到后续工序时间或机台变更。</p>'
          : `<div class="table-wrap"><table>
              <thead><tr><th>批次 / 制造单</th><th>工站</th><th>机台变化</th><th>原排程时间</th><th>调整后时间</th><th>时间变化</th></tr></thead>
              <tbody>
                ${tasks.slice(0, 30).map(t => `
                  <tr>
                    <td><strong>${t.lot_id}</strong></td>
                    <td><span class="badge badge-teal">${t.station}</span></td>
                    <td>${t.machine_changed ? `${t.prev_machine} → <strong>${t.new_machine}</strong>` : t.new_machine}</td>
                    <td>${t.prev_start.replace('T', ' ')}</td>
                    <td>${t.new_start.replace('T', ' ')}</td>
                    <td><span class="badge ${t.delta_minutes > 0 ? 'badge-red' : 'badge-green'}">${t.delta_minutes > 0 ? '+' : ''}${t.delta_minutes} 分钟</span></td>
                  </tr>
                `).join('')}
              </tbody>
            </table></div>`}
      </div>
    `;
    $('imp-close').onclick = () => {
      $('modal-card').style.width = '';
      $('modal-backdrop').hidden = true;
    };
  }

  async function init() {
    try {
      const [ws, sc] = await Promise.all([api('/api/v2/workspace'), api('/api/v2/scenarios')]);
      state.dataset = ws.dataset;
      state.currentPlan = ws.current_plan;
      state.savedPlans = ws.saved_plans || [];
      state.canUndo = Boolean(ws.can_undo);
      state.mesConfig = ws.mes_config;
      state.scenarios = sc.scenarios || [];
      state.selectedStrategy = (ws.current_plan && ws.current_plan.strategy) || 'balanced';
      if (state.savedPlans.length >= 1) state.compareA = state.savedPlans[0].plan_id;
      if (state.savedPlans.length >= 2) state.compareB = state.savedPlans[1].plan_id;
      render();
    } catch (err) {
      $('workspace-body').innerHTML = `<div class="card"><div class="card-body">初始化失败：${err.message}</div></div>`;
    }
  }

  async function runSchedule(strategy = state.selectedStrategy, impactLabel = null) {
    setBusy(true);
    try {
      const pinned = (state.currentPlan && state.currentPlan.tasks || [])
        .filter(t => state.pinnedTaskIds.has(t.task_id))
        .map(t => ({ ...t, pinned: true }));
      const res = await api('/api/v2/schedule', {
        method: 'POST',
        body: JSON.stringify({
          strategy,
          pinned_tasks: pinned,
          manual_overrides: state.manualOverrides,
          impact_label: impactLabel,
        }),
      });
      state.currentPlan = res.plan;
      state.selectedStrategy = strategy;
      if (res.impact) state.impact = res.impact;
      await refreshWorkspaceMeta();
      showToast(`已生成「${res.plan.plan_name}」`);
      render();
    } catch (err) {
      showToast(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function refreshWorkspaceMeta() {
    const ws = await api('/api/v2/workspace');
    state.dataset = ws.dataset;
    state.savedPlans = ws.saved_plans || [];
    state.canUndo = Boolean(ws.can_undo);
    state.mesConfig = ws.mes_config;
    if (state.savedPlans.length && !state.compareA) state.compareA = state.savedPlans[0].plan_id;
    if (state.savedPlans.length >= 2 && !state.compareB) state.compareB = state.savedPlans[1].plan_id;
  }

  async function undoLastChange() {
    setBusy(true);
    try {
      const res = await api('/api/v2/plans/undo', { method: 'POST', body: JSON.stringify({}) });
      state.dataset = res.dataset;
      state.currentPlan = res.plan;
      state.canUndo = Boolean(res.can_undo);
      state.impact = null;
      state.manualOverrides = {};
      await refreshWorkspaceMeta();
      showToast(`已回退至上一方案：${res.plan.plan_name}`);
      render();
    } catch (e) {
      showToast(e.message);
    } finally {
      setBusy(false);
    }
  }
  function render() {
    updateHeaderAndSidebar();
    const body = $('workspace-body');
    if (!state.dataset || !state.currentPlan) {
      body.innerHTML = '<div class="card"><div class="card-body">正在加载排产数据…</div></div>';
      return;
    }
    if (state.view === 'dashboard') renderDashboard(body);
    else if (state.view === 'gantt') renderGanttView(body);
    else if (state.view === 'compare') renderCompareView(body);
    else if (state.view === 'exceptions') renderExceptionsView(body);
    else if (state.view === 'deviation') renderDeviationView(body);
    else if (state.view === 'orders') renderOrdersView(body);
    else if (state.view === 'machines') renderMachinesView(body);
    else if (state.view === 'setup') renderSetupMatrixView(body);
    else if (state.view === 'sandbox') renderSandboxView(body);
    else if (state.view === 'plans') renderPlansView(body);
  }

  // -------------------------------------------------------------------------
  // 1. 总览工作台
  // -------------------------------------------------------------------------
  function renderDashboard(body) {
    const k = state.currentPlan.kpis;
    const otdCls = k.otd_rate >= 90 ? 'good' : k.otd_rate >= 70 ? 'warn' : 'bad';
    const stations = state.currentPlan.station_metrics || [];
    const lateOrders = (state.currentPlan.order_delivery || []).filter(o => !o.on_time);
    const orders = state.dataset.orders || [];
    const salesOrderCount = new Set(orders.map(o => o.sales_order).filter(Boolean)).size;
    const totalLots = (state.currentPlan.order_delivery || []).reduce((acc, o) => acc + (o.lot_count || 1), 0);
    const machines = state.dataset.machines || [];
    const availMachines = machines.filter(m => m.status !== '停机' && m.status !== '锁定').length;
    const wipCount = (state.dataset.wip || []).length;
    const pkgCount = Object.keys(state.dataset.routings || {}).length;

    body.innerHTML = `
      <section class="kpi-grid" style="grid-template-columns:repeat(4,minmax(0,1fr));margin-bottom:14px">
        <div class="kpi-card" style="padding:14px 18px">
          <div class="kpi-label"><span>客户订单数</span><span class="badge badge-gray">${pkgCount} 种封装</span></div>
          <div class="kpi-value" style="font-size:24px">${salesOrderCount} <small style="font-size:13px;font-weight:500;color:var(--muted)">个</small></div>
        </div>
        <div class="kpi-card" style="padding:14px 18px">
          <div class="kpi-label"><span>制造单 / 拆批数</span><span class="badge badge-teal">${totalLots} 批次</span></div>
          <div class="kpi-value" style="font-size:24px">${orders.length} <small style="font-size:13px;font-weight:500;color:var(--muted)">张</small></div>
        </div>
        <div class="kpi-card" style="padding:14px 18px">
          <div class="kpi-label"><span>车间设备总数</span><span class="badge badge-green">可用 ${availMachines} 台</span></div>
          <div class="kpi-value" style="font-size:24px">${machines.length} <small style="font-size:13px;font-weight:500;color:var(--muted)">台</small></div>
        </div>
        <div class="kpi-card" style="padding:14px 18px">
          <div class="kpi-label"><span>当前在制 WIP</span><span class="badge badge-gray">7 工站</span></div>
          <div class="kpi-value" style="font-size:24px">${wipCount} <small style="font-size:13px;font-weight:500;color:var(--muted)">批</small></div>
        </div>
      </section>

      <section class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label"><span>订单准交率 (OTD)</span><span class="badge ${k.late_orders ? 'badge-amber' : 'badge-green'}">${k.on_time_orders}/${k.total_orders} 单</span></div>
          <div class="kpi-value ${otdCls}">${k.otd_rate}%</div>
          <div class="kpi-sub">逾期订单 ${k.late_orders} 单 · 最大逾期 ${k.max_delay_hours}h</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>总完工周期 (Makespan)</span><span class="badge badge-teal">${k.total_tasks} 批次工序</span></div>
          <div class="kpi-value">${k.makespan_hours}h</div>
          <div class="kpi-sub">未排任务 ${k.unscheduled_count} 条</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>累计换型换模耗时</span><span class="badge badge-amber">${k.setup_count} 次换线</span></div>
          <div class="kpi-value">${k.total_setup_hours}h</div>
          <div class="kpi-sub">同封装聚合可显著压降该指标</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>平均设备负荷率</span><span class="badge badge-teal">7 工站</span></div>
          <div class="kpi-value">${k.avg_utilization}%</div>
          <div class="kpi-sub">含在制 WIP 与计划保养扣除</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label"><span>当前瓶颈工站</span><span class="badge ${k.bottleneck_util >= 78 ? 'badge-red' : 'badge-green'}">${k.bottleneck_util >= 78 ? '高负载预警' : '运行平稳'}</span></div>
          <div class="kpi-value">${k.bottleneck_station}</div>
          <div class="kpi-sub">峰值负荷率 ${k.bottleneck_util}%</div>
        </div>
      </section>

      <div class="card">
        <div class="card-head">
          <div>
            <h2>排产策略调度台</h2>
            <small>选择优化目标并重新排程；系统自动保留在制 WIP 占用与甘特图已锁定 (📌) 任务</small>
          </div>
          <button class="btn btn-primary" id="dash-run-btn">▶ 按所选策略生成方案</button>
        </div>
        <div class="card-body">
          <div class="strategy-grid">
            ${STRATEGIES.map(s => `
              <button type="button" class="strategy-card ${state.selectedStrategy === s.id ? 'active' : ''}" data-strat="${s.id}">
                <strong>${s.name}</strong>
                <span>${s.desc}</span>
              </button>
            `).join('')}
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <div>
              <h2>工站负荷与瓶颈热力分析</h2>
              <small>负荷 ≥ 78% 自动标红为瓶颈工站</small>
            </div>
            <button class="btn btn-sm btn-outline" id="dash-to-gantt">查看甘特图 →</button>
          </div>
          <div class="card-body">
            <div class="station-bars">
              ${stations.map(s => {
                const cls = s.utilization >= 78 ? 'hot' : s.utilization >= 55 ? 'warm' : '';
                return `
                  <div class="station-bar-row">
                    <div><strong>${s.station}</strong> <small style="color:var(--muted)">(${s.available_machines}/${s.total_machines}台)</small></div>
                    <div class="bar-track"><div class="bar-fill ${cls}" style="width:${s.utilization}%"></div></div>
                    <div style="text-align:right;font-weight:700">${s.utilization}%</div>
                  </div>
                `;
              }).join('')}
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head">
            <div>
              <h2>交期预警与异常诊断</h2>
              <small>自动追溯逾期订单的排队/换型/发料根因</small>
            </div>
            <button class="btn btn-sm btn-outline" id="dash-to-orders">全部订单 →</button>
          </div>
          <div class="card-body">
            ${lateOrders.length === 0
              ? '<div style="padding:20px 0;color:var(--green);font-weight:600">✓ 当前方案所有订单均预计按期交付，无逾期风险。</div>'
              : `<div class="table-wrap"><table>
                  <thead><tr><th>制造单号</th><th>封装</th><th>逾期</th><th>根因诊断</th></tr></thead>
                  <tbody>
                    ${lateOrders.slice(0, 6).map(o => `
                      <tr>
                        <td><strong>${o.order_code}</strong>${o.is_rush ? ' <span class="badge badge-red">急</span>' : ''}</td>
                        <td>${o.package}</td>
                        <td><span class="badge badge-red">+${o.delay_hours}h</span></td>
                        <td>${o.root_cause}</td>
                      </tr>
                    `).join('')}
                  </tbody>
                </table></div>`}
          </div>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-strat]').forEach(btn => {
      btn.onclick = () => {
        state.selectedStrategy = btn.dataset.strat;
        renderDashboard(body);
      };
    });
    body.querySelector('#dash-run-btn').onclick = () => runSchedule(state.selectedStrategy);
    body.querySelector('#dash-to-gantt').onclick = () => { state.view = 'gantt'; render(); };
    body.querySelector('#dash-to-orders').onclick = () => { state.view = 'orders'; render(); };
  }

  // -------------------------------------------------------------------------
  // 2. 交互式甘特图视图
  // -------------------------------------------------------------------------
  function renderGanttView(body) {
    body.innerHTML = `<div id="gantt-mount"></div>`;
    window.ApsGantt.render(body.querySelector('#gantt-mount'), {
      dataset: state.dataset,
      plan: state.currentPlan,
      state,
      onFilterChange: patch => {
        Object.assign(state, patch);
        renderGanttView(body);
      },
      onTaskClick: taskId => openTaskDrawer(taskId),
      onWipClick: lotId => openWipDelayModal(lotId),
      onTaskDrop: async (task, targetMachine, newStartIso) => {
        state.manualOverrides[task.task_id] = {
          machine: targetMachine,
          start_time: newStartIso,
        };
        await runSchedule(state.selectedStrategy, `拖拽调整 ${task.lot_id} (${task.station}) 至 ${targetMachine}`);
      },
    });
  }

  function openTaskDrawer(taskId) {
    const task = (state.currentPlan.tasks || []).find(t => t.task_id === taskId);
    if (!task) return;
    const procKey = task.station === 'DB' ? task.db_process : (task.station === 'WB' ? task.wb_process : task.package);
    const sameStationMachines = (state.dataset.machines || []).filter(m => {
      if (m.station !== task.station || m.status === '停机' || m.status === '锁定') return false;
      if (!m.qualified_packages.includes(task.package)) return false;
      const cfg = m.uph_configs && m.uph_configs[procKey];
      return !cfg || cfg.supported !== false;
    });
    const isPinned = state.pinnedTaskIds.has(task.task_id);

    $('drawer-backdrop').hidden = false;
    const drawer = $('detail-drawer');
    drawer.hidden = false;
    drawer.innerHTML = `
      <div class="drawer-head">
        <div>
          <span class="badge badge-teal">${task.station} 工站</span>
          <h2 style="margin:6px 0 0;font-size:20px">${task.lot_id}</h2>
        </div>
        <button class="btn btn-sm btn-outline" id="drawer-close">✕</button>
      </div>
      <div class="drawer-body">
        <div class="form-field"><label>制造单号 / 客户</label><div><strong>${task.order_code}</strong> · ${task.customer || '-'}</div></div>
        <div class="form-field"><label>封装与工艺需求</label><div>${task.package} · <strong>${task.db_process || '单芯工艺'}</strong> / <strong>${task.wb_process || '焊线1'}</strong> · ${Number(task.qty).toLocaleString()} 只</div></div>
        <div class="form-field"><label>当前分配设备</label><div><strong>${task.machine}</strong> ${task.is_batched ? '<span class="badge badge-teal">OVEN 合批</span>' : ''}</div></div>
        <div class="form-field"><label>排程时间窗</label><div>${task.start_time.replace('T', ' ')} → ${task.end_time.replace('T', ' ')}</div></div>
        <div class="form-field"><label>工时拆解</label><div>换型 ${task.setup_minutes} 分钟 · 加工 ${task.process_minutes} 分钟</div></div>
        <hr style="border:0;border-top:1px solid var(--line);margin:18px 0">
        <div class="form-field">
          <label>手动改派同资质机台</label>
          <select id="drawer-reassign-sel">
            ${sameStationMachines.map(m => `<option value="${m.id}" ${m.id === task.machine ? 'selected' : ''}>${m.id} (${m.status})</option>`).join('')}
          </select>
        </div>
        <div class="form-field">
          <label>调整最早开始时间（可选，用于顺延工序位置）</label>
          <input id="drawer-start-inp" type="datetime-local" value="${task.start_time.slice(0, 16)}">
        </div>
        <div style="display:flex;gap:10px;margin-top:16px">
          <button class="btn btn-primary" id="drawer-apply-reassign" style="flex:1">应用调整并重排评估影响</button>
          <button class="btn btn-outline" id="drawer-toggle-pin">${isPinned ? '取消锁定' : '📌 锁定该任务'}</button>
        </div>
        <button class="btn btn-ghost" id="drawer-highlight-lot" style="width:100%;margin-top:10px">⚡ 在甘特图用箭头串联该批次全流程</button>
        <p style="font-size:12px;color:var(--muted);margin-top:12px">调整机台或开始时间后，系统会自动重排并弹出影响范围评估，可查看对后续工序的联动影响。</p>
      </div>
    `;

    drawer.querySelector('#drawer-close').onclick = closeDrawer;
    $('drawer-backdrop').onclick = closeDrawer;
    drawer.querySelector('#drawer-toggle-pin').onclick = () => {
      if (isPinned) state.pinnedTaskIds.delete(task.task_id);
      else state.pinnedTaskIds.add(task.task_id);
      task.pinned = !isPinned;
      closeDrawer();
      render();
      showToast(isPinned ? '已解除任务锁定' : '已锁定该任务');
    };
    drawer.querySelector('#drawer-highlight-lot').onclick = () => {
      state.ganttHighlightLot = task.lot_id;
      closeDrawer();
      state.view = 'gantt';
      render();
    };
    drawer.querySelector('#drawer-apply-reassign').onclick = async () => {
      const targetMid = drawer.querySelector('#drawer-reassign-sel').value;
      const startVal = drawer.querySelector('#drawer-start-inp').value;
      state.manualOverrides[task.task_id] = {
        machine: targetMid,
        start_time: startVal || undefined,
      };
      closeDrawer();
      await runSchedule(state.selectedStrategy, `调整工序 ${task.lot_id} (${task.station}) 排程位置`);
    };
  }

  function closeDrawer() {
    $('drawer-backdrop').hidden = true;
    $('detail-drawer').hidden = true;
  }

  // -------------------------------------------------------------------------
  // 3. What-If 多方案对比视图 (M6)
  // -------------------------------------------------------------------------
  function renderCompareView(body) {
    const plans = state.savedPlans || [];
    const options = plans.map(p => `<option value="${p.plan_id}">${p.plan_name}</option>`).join('');
    const cr = state.compareResult;

    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>What-If 多方案指标对比</h2>
            <small>选择两套已生成方案进行 KPI 与订单交付差异对比；可先在工作台切换不同策略生成多套方案</small>
          </div>
          <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
            <select id="cmp-a" style="height:36px;border:1px solid var(--line);border-radius:8px;padding:0 10px">${options}</select>
            <span>vs</span>
            <select id="cmp-b" style="height:36px;border:1px solid var(--line);border-radius:8px;padding:0 10px">${options}</select>
            <button class="btn btn-primary" id="btn-run-compare">开始对比</button>
            <button class="btn btn-outline" id="btn-gen-alt">快速生成「最少换型」方案</button>
          </div>
        </div>
        ${cr ? `
          <div class="card-body">
            <div class="kpi-grid" style="grid-template-columns:repeat(4,1fr)">
              <div class="kpi-card">
                <div class="kpi-label">准交率 (OTD) 变化</div>
                <div class="kpi-value ${cr.deltas.otd_rate >= 0 ? 'good' : 'bad'}">${cr.deltas.otd_rate >= 0 ? '+' : ''}${cr.deltas.otd_rate}%</div>
                <div class="kpi-sub">${cr.plan_a.kpis.otd_rate}% → ${cr.plan_b.kpis.otd_rate}%</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">总换型耗时变化</div>
                <div class="kpi-value ${cr.deltas.total_setup_hours <= 0 ? 'good' : 'warn'}">${cr.deltas.total_setup_hours >= 0 ? '+' : ''}${cr.deltas.total_setup_hours}h</div>
                <div class="kpi-sub">${cr.plan_a.kpis.total_setup_hours}h → ${cr.plan_b.kpis.total_setup_hours}h</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">Makespan 变化</div>
                <div class="kpi-value">${cr.deltas.makespan_hours >= 0 ? '+' : ''}${cr.deltas.makespan_hours}h</div>
                <div class="kpi-sub">${cr.plan_a.kpis.makespan_hours}h → ${cr.plan_b.kpis.makespan_hours}h</div>
              </div>
              <div class="kpi-card">
                <div class="kpi-label">平均设备负荷变化</div>
                <div class="kpi-value">${cr.deltas.avg_utilization >= 0 ? '+' : ''}${cr.deltas.avg_utilization}%</div>
                <div class="kpi-sub">${cr.plan_a.kpis.avg_utilization}% → ${cr.plan_b.kpis.avg_utilization}%</div>
              </div>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr><th>制造单号</th><th>封装</th><th>承诺交期</th><th>方案 A 完工</th><th>方案 B 完工</th><th>完工差异</th></tr></thead>
                <tbody>
                  ${cr.order_diffs.slice(0, 15).map(d => `
                    <tr>
                      <td><strong>${d.order_code}</strong></td>
                      <td>${d.package}</td>
                      <td>${d.due_time.replace('T', ' ')}</td>
                      <td>${d.finish_a.replace('T', ' ')} ${d.on_time_a ? '<span class="badge badge-green">准</span>' : '<span class="badge badge-red">延</span>'}</td>
                      <td>${d.finish_b.replace('T', ' ')} ${d.on_time_b ? '<span class="badge badge-green">准</span>' : '<span class="badge badge-red">延</span>'}</td>
                      <td><strong style="color:${d.diff_hours <= 0 ? 'var(--green)' : 'var(--red)'}">${d.diff_hours > 0 ? '+' : ''}${d.diff_hours}h</strong></td>
                    </tr>
                  `).join('')}
                </tbody>
              </table>
            </div>
          </div>
        ` : '<div class="card-body" style="color:var(--muted)">请选择两套方案并点击“开始对比”，或点击右侧按钮快速生成对比方案。</div>'}
      </div>
    `;

    if (state.compareA) body.querySelector('#cmp-a').value = state.compareA;
    if (state.compareB) body.querySelector('#cmp-b').value = state.compareB;
    body.querySelector('#btn-run-compare').onclick = async () => {
      state.compareA = body.querySelector('#cmp-a').value;
      state.compareB = body.querySelector('#cmp-b').value;
      try {
        state.compareResult = await api('/api/v2/plans/compare', {
          method: 'POST',
          body: JSON.stringify({ plan_a_id: state.compareA, plan_b_id: state.compareB }),
        });
        renderCompareView(body);
      } catch (e) { showToast(e.message); }
    };
    body.querySelector('#btn-gen-alt').onclick = async () => {
      const prevId = state.currentPlan.plan_id;
      await runSchedule('min_setup');
      state.compareA = prevId;
      state.compareB = state.currentPlan.plan_id;
      state.compareResult = await api('/api/v2/plans/compare', {
        method: 'POST',
        body: JSON.stringify({ plan_a_id: state.compareA, plan_b_id: state.compareB }),
      });
      renderCompareView(body);
    };
  }

  // -------------------------------------------------------------------------
  // 3B. 异常中心与统计报表视图
  // -------------------------------------------------------------------------
  async function renderExceptionsView(body) {
    body.innerHTML = '<div class="card"><div class="card-body">正在加载异常统计报表…</div></div>';
    try {
      const period = state.exceptionPeriod || 'month';
      const data = await api(`/api/v2/exceptions?period=${period}`);
      const topMach = data.machine_ranking[0];
      const maxCnt = Math.max(1, ...(data.machine_ranking || []).map(x => x.count));

      body.innerHTML = `
        <section class="kpi-grid" style="grid-template-columns:repeat(4,1fr)">
          <div class="kpi-card">
            <div class="kpi-label"><span>${period === 'week' ? '本周' : '本月'}异常总次数</span></div>
            <div class="kpi-value warn">${data.total_events}</div>
            <div class="kpi-sub">含在制延迟 / 机台故障 / 紧急插单</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label"><span>累计影响后续制造单</span></div>
            <div class="kpi-value bad">${data.total_affected_orders}</div>
            <div class="kpi-sub">累计影响工序 ${data.total_affected_tasks} 个</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label"><span>累计异常停机/延迟时长</span></div>
            <div class="kpi-value">${Math.round(data.total_delay_minutes / 60 * 10) / 10}h</div>
            <div class="kpi-sub">共 ${data.total_delay_minutes} 分钟</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label"><span>高频异常重点设备</span></div>
            <div class="kpi-value">${topMach ? topMach.machine_id : '-'}</div>
            <div class="kpi-sub">${topMach ? `异常 ${topMach.count} 次 · 建议优先排查保养` : '暂无异常'}</div>
          </div>
        </section>

        <div class="card">
          <div class="card-head">
            <div><h2>异常设备改进分析与时间范围筛选</h2><small>统计各设备异常频次与影响工单数，辅助制定设备预防性保养计划</small></div>
            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
              <div class="segmented">
                <button type="button" data-exc-period="week" class="${period === 'week' ? 'active' : ''}">本周异常</button>
                <button type="button" data-exc-period="month" class="${period === 'month' ? 'active' : ''}">本月异常</button>
              </div>
              <button class="btn btn-ghost" id="exc-wip-btn">⏱ 提交在制延迟</button>
              <a class="btn btn-primary" href="/api/v2/exceptions/export?period=${period}">导出异常报表 (.xlsx)</a>
            </div>
          </div>
          <div class="card-body">
            <div class="station-bars">
              ${data.machine_ranking.map(m => `
                <div class="station-bar-row" style="grid-template-columns:130px 1fr 190px">
                  <div><strong>${m.machine_id}</strong> <small style="color:var(--muted)">(${m.count}次)</small></div>
                  <div class="bar-track"><div class="bar-fill ${m.count >= 2 ? 'hot' : 'warm'}" style="width:${Math.round(m.count / maxCnt * 100)}%"></div></div>
                  <div style="text-align:right;font-size:12px">影响 <strong>${m.affected_orders}</strong> 单 · 耗时 ${m.total_delay_minutes}分</div>
                </div>
              `).join('') || '<div style="color:var(--muted)">该时间范围内暂无设备异常记录。</div>'}
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-head"><h2>异常事件明细台账 (${data.logs.length} 条)</h2></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>编号</th><th>发生时间</th><th>异常类型</th><th>关联对象</th><th>关联设备</th><th>延迟/停机</th><th>影响工单数</th><th>影响工序数</th><th>OTD变化</th><th>原因说明</th></tr></thead>
              <tbody>
                ${data.logs.map(x => `
                  <tr>
                    <td><strong>${x.id}</strong></td>
                    <td>${x.occurred_at.replace('T', ' ')}</td>
                    <td><span class="badge ${x.type === '机台故障' ? 'badge-red' : x.type === '在制延迟' ? 'badge-amber' : 'badge-teal'}">${x.type}</span></td>
                    <td>${x.target}</td>
                    <td>${x.machine_id || '-'}</td>
                    <td>${x.delay_minutes ? `${x.delay_minutes} 分钟` : '-'}</td>
                    <td><strong>${x.affected_orders}</strong> 单</td>
                    <td>${x.affected_tasks} 个</td>
                    <td>${x.otd_delta ? `${x.otd_delta > 0 ? '+' : ''}${x.otd_delta}%` : '-'}</td>
                    <td>${x.reason}</td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        </div>
      `;

      body.querySelectorAll('[data-exc-period]').forEach(btn => {
        btn.onclick = () => { state.exceptionPeriod = btn.dataset.excPeriod; renderExceptionsView(body); };
      });
      body.querySelector('#exc-wip-btn').onclick = () => openWipDelayModal();
    } catch (e) {
      body.innerHTML = `<div class="card"><div class="card-body">加载失败：${e.message}</div></div>`;
    }
  }

  // -------------------------------------------------------------------------
  // 3C. 计划与实际执行偏差看板 (Plan vs Actual)
  // -------------------------------------------------------------------------
  async function renderDeviationView(body) {
    body.innerHTML = '<div class="card"><div class="card-body">正在对比计划与模拟 MES 执行实绩…</div></div>';
    try {
      const data = await api('/api/v2/deviation');
      const k = data.kpis;
      body.innerHTML = `
        <section class="kpi-grid" style="grid-template-columns:repeat(4,1fr)">
          <div class="kpi-card">
            <div class="kpi-label"><span>计划准时开工率</span></div>
            <div class="kpi-value ${k.start_adherence_rate >= 80 ? 'good' : 'warn'}">${k.start_adherence_rate}%</div>
            <div class="kpi-sub">已跟踪 ${k.tracked_tasks} 个执行批次工序</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label"><span>计划准时完工率</span></div>
            <div class="kpi-value ${k.finish_adherence_rate >= 75 ? 'good' : 'warn'}">${k.finish_adherence_rate}%</div>
            <div class="kpi-sub">允许偏差阈值 ±10 分钟</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label"><span>平均完工时间偏差</span></div>
            <div class="kpi-value">${k.avg_dev_minutes} 分钟</div>
            <div class="kpi-sub">来源：本地沙箱模拟 MES 报工</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label"><span>超阈值预警工序 (>30分)</span></div>
            <div class="kpi-value ${k.over_threshold_count ? 'bad' : 'good'}">${k.over_threshold_count}</div>
            <div class="kpi-sub">建议触发滚动重排以修正下游计划</div>
          </div>
        </section>

        <div class="card">
          <div class="card-head">
            <div><h2>计划 vs 实际执行偏差明细</h2><small>对比排产计划与 MES 进出站实绩；接入客户 MES 后自动读取现场报工数据</small></div>
            <button class="btn btn-primary" id="btn-dev-reschedule">↻ 按当前执行偏差触发滚动重排</button>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>批次号</th><th>制造单</th><th>工站</th><th>机台</th><th>计划开始</th><th>实际开始</th><th>计划完工</th><th>实际完工</th><th>完工偏差</th><th>状态</th></tr></thead>
              <tbody>
                ${data.rows.map(r => `
                  <tr>
                    <td><strong>${r.lot_id}</strong></td>
                    <td>${r.order_code}</td>
                    <td><span class="badge badge-teal">${r.station}</span></td>
                    <td>${r.machine}</td>
                    <td>${r.planned_start.replace('T', ' ')}</td>
                    <td>${r.actual_start.replace('T', ' ')}</td>
                    <td>${r.planned_end.replace('T', ' ')}</td>
                    <td>${r.actual_end.replace('T', ' ')}</td>
                    <td><strong style="color:${r.end_dev_min > 30 ? 'var(--red)' : r.end_dev_min > 10 ? 'var(--amber)' : 'var(--green)'}">${r.end_dev_min > 0 ? '+' : ''}${r.end_dev_min} 分钟</strong></td>
                    <td><span class="badge ${r.status === '严重延误预警' ? 'badge-red' : r.status === '轻微延迟' ? 'badge-amber' : 'badge-green'}">${r.status}</span></td>
                  </tr>
                `).join('')}
              </tbody>
            </table>
          </div>
        </div>
      `;
      body.querySelector('#btn-dev-reschedule').onclick = () => runSchedule(state.selectedStrategy, '按执行实绩偏差滚动重排');
    } catch (e) {
      body.innerHTML = `<div class="card"><div class="card-body">加载失败：${e.message}</div></div>`;
    }
  }

  // -------------------------------------------------------------------------
  // 4. 工艺路线与订单视图 (M2)
  // -------------------------------------------------------------------------
  function renderOrdersView(body) {
    const routings = state.dataset.routings || {};
    const delivery = state.currentPlan.order_delivery || [];
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>多封装工艺路线与拆批设置</h2>
            <small>制造单数量超过「单批上限」时自动拆分为多批流转；数量不超过上限时不拆分，整单作为一个批次</small>
          </div>
          <button class="btn btn-primary" id="btn-save-lot-sizes">保存拆批设置并重排</button>
        </div>
        <div class="card-body">
          <div class="grid-equal">
            ${Object.entries(routings).map(([pkg, r]) => `
              <div style="border:1px solid var(--line);border-radius:10px;padding:14px 16px;background:#fafcfd">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:8px;flex-wrap:wrap">
                  <strong style="font-size:15px"><span class="legend-swatch" style="background:${r.color};margin-right:8px"></span>${pkg}</strong>
                  <label style="display:inline-flex;align-items:center;gap:6px;font-size:12px;color:var(--ink-soft)">
                    <span>拆批上限</span>
                    <input type="number" min="1000" step="5000" class="lot-size-inp" data-pkg="${pkg}" value="${r.lot_size}" style="width:96px;height:30px;padding:0 8px;border:1px solid var(--line);border-radius:6px;font-size:12px">
                    <span>只/批</span>
                  </label>
                </div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;font-size:12px">
                  ${r.steps.map((st, idx) => `${idx > 0 ? '<span style="color:var(--muted)">→</span>' : ''}<span class="badge badge-gray">${st}</span>`).join('')}
                </div>
              </div>
            `).join('')}
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h2>客户订单 → 制造单 → 批次交期明细 (${delivery.length} 张制造单)</h2><small>点击任意制造单行可展开/折叠查看其下所有拆分批次的预计完工时间与状态</small></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>客户订单号</th><th>制造单号</th><th>客户</th><th>封装</th><th>工艺需求 (DB/WB)</th><th>数量</th><th>拆批情况</th><th>优先级</th><th>发料时间</th><th>承诺交期</th><th>预计完工</th><th>状态</th><th>操作</th></tr></thead>
            <tbody>
              ${delivery.map(o => {
                const isExp = state.expandedOrders.has(o.order_code);
                const lots = o.lots || [];
                const lotRowsHtml = isExp ? lots.map(l => `
                  <tr class="lot-sub-row">
                    <td></td>
                    <td colspan="2" style="padding-left:24px">↳ 批次 <strong>${l.lot_id}</strong></td>
                    <td>${o.package}</td>
                    <td>${o.db_process || '-'} · ${o.wb_process || '-'}</td>
                    <td>${Number(l.qty).toLocaleString()} 只</td>
                    <td>共 ${l.step_count} 道工序 · 终站 ${l.last_machine}</td>
                    <td>-</td>
                    <td>${l.planned_start.replace('T', ' ')}</td>
                    <td>${o.due_time.replace('T', ' ')}</td>
                    <td><strong>${l.estimated_finish.replace('T', ' ')}</strong></td>
                    <td>${l.on_time ? '<span class="badge badge-green">准交</span>' : `<span class="badge badge-red">逾期 +${l.delay_hours}h</span>`}</td>
                    <td></td>
                  </tr>
                `).join('') : '';
                return `
                  <tr class="mo-row" data-mo-toggle="${o.order_code}">
                    <td><span class="badge badge-gray">${o.sales_order || '-'}</span></td>
                    <td><span class="mo-chevron">${isExp ? '▼' : '▶'}</span><strong>${o.order_code}</strong>${o.is_rush ? ' <span class="badge badge-red">急单</span>' : ''}</td>
                    <td>${o.customer}</td>
                    <td>${o.package}</td>
                    <td><span class="badge badge-teal">${o.db_process || '单芯工艺'}</span> <span class="badge badge-gray">${o.wb_process || '焊线1'}</span></td>
                    <td>${Number(o.qty).toLocaleString()}</td>
                    <td>${o.is_split ? `<span class="badge badge-teal">已拆 ${o.lot_count} 批</span>` : '<span class="badge badge-gray">整单 1 批</span>'}</td>
                    <td>${o.priority}</td>
                    <td>${o.release_time.replace('T', ' ')}</td>
                    <td>${o.due_time.replace('T', ' ')}</td>
                    <td>${o.estimated_finish.replace('T', ' ')}</td>
                    <td>${o.on_time ? '<span class="badge badge-green">准交</span>' : `<span class="badge badge-red">逾期 +${o.delay_hours}h</span>`}</td>
                    <td>
                      <button class="btn btn-sm ${o.is_rush ? 'btn-outline' : 'btn-ghost'}" data-rush-toggle="${o.order_code}" data-next-rush="${o.is_rush ? '0' : '1'}">
                        ${o.is_rush ? '取消急单' : '设为急单'}
                      </button>
                    </td>
                  </tr>
                  ${lotRowsHtml}
                `;
              }).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-mo-toggle]').forEach(row => {
      row.onclick = e => {
        if (e.target.closest('[data-rush-toggle]')) return;
        const code = row.dataset.moToggle;
        if (state.expandedOrders.has(code)) state.expandedOrders.delete(code);
        else state.expandedOrders.add(code);
        renderOrdersView(body);
      };
    });

    body.querySelector('#btn-save-lot-sizes').onclick = async () => {
      const lot_sizes = {};
      body.querySelectorAll('.lot-size-inp').forEach(inp => {
        lot_sizes[inp.dataset.pkg] = Number(inp.value || 50000);
      });
      try {
        await api('/api/v2/routings/lot-size', {
          method: 'POST',
          body: JSON.stringify({ lot_sizes }),
        });
        await runSchedule(state.selectedStrategy, '修改拆批上限设置');
      } catch (e) { showToast(e.message); }
    };

    body.querySelectorAll('[data-rush-toggle]').forEach(btn => {
      btn.onclick = async () => {
        setBusy(true);
        try {
          const isRush = btn.dataset.nextRush === '1';
          const res = await api('/api/v2/orders/rush', {
            method: 'POST',
            body: JSON.stringify({ order_code: btn.dataset.rushToggle, is_rush: isRush }),
          });
          state.dataset = res.dataset;
          state.currentPlan = res.plan;
          state.impact = res.impact;
          await refreshWorkspaceMeta();
          showToast(isRush ? `已将 ${btn.dataset.rushToggle} 设为急单并重排` : `已取消 ${btn.dataset.rushToggle} 急单状态`);
          renderOrdersView(body);
          renderImpactBanner();
        } catch (e) { showToast(e.message); }
        finally { setBusy(false); }
      };
    });
  }

  // -------------------------------------------------------------------------
  // 5. 设备台账与换型矩阵视图 (M2 - 按工站分组 + UPH 可配置)
  // -------------------------------------------------------------------------
  function renderMachinesView(body) {
    const machines = state.dataset.machines || [];
    const board = (state.currentPlan && state.currentPlan.machine_board) || {};
    const stationOrder = ['DB', 'WB', 'MD', 'OVEN', 'TP', 'CP', 'TS'];
    const stationNames = {
      DB: 'DB 固晶 (8台)', WB: 'WB 焊线 (20台)', MD: 'MD 塑封 (1台)',
      OVEN: 'OVEN 后固化 (2台)', TP: 'TP 电镀外协 (1线/24h)', CP: 'CP 切筋成型 (1台)', TS: 'TS 测试编带 (10台)',
    };
    const activeFilter = state.machineStationFilter || 'ALL';
    const visibleStations = stationOrder.filter(st => {
      if (activeFilter !== 'ALL' && st !== activeFilter) return false;
      return machines.some(m => m.station === st);
    });

    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h2>设备台账（按工站划分）与实时运行看板</h2>
            <small>动态呈现设备运行/空闲/故障状态、当前在制批次进度及下一步待加工批次（接入 MES 后实时同步）</small>
          </div>
          <div class="segmented">
            <button type="button" data-st-filter="ALL" class="${activeFilter === 'ALL' ? 'active' : ''}">全部工站</button>
            ${stationOrder.map(st => `<button type="button" data-st-filter="${st}" class="${activeFilter === st ? 'active' : ''}">${st}</button>`).join('')}
          </div>
        </div>
        <div class="card-body">
          ${visibleStations.map(st => {
            const group = machines.filter(m => m.station === st);
            const avail = group.filter(m => m.status !== '停机' && m.status !== '锁定').length;
            return `
              <div style="margin-bottom:22px">
                <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:#f3f7f8;border-left:4px solid var(--accent);border-radius:6px;margin-bottom:12px">
                  <strong style="font-size:14px">${stationNames[st] || st}</strong>
                  <span style="font-size:12px;color:var(--muted)">可用 ${avail} / 共 ${group.length} 台</span>
                </div>
                <div class="machine-grid">
                  ${group.map(m => {
                    const rt = board[m.id] || {};
                    const disp = rt.display_status || (m.status === '停机' ? '故障中' : m.status === '可用' ? '空闲' : m.status);
                    const isDown = disp === '故障中' || disp === '锁定';
                    const isRun = disp === '运行中';
                    const badgeCls = isRun ? 'badge-teal' : disp === '空闲' ? 'badge-green' : 'badge-red';
                    const cfgEntries = Object.entries(m.uph_configs || {});
                    const supportedKeys = cfgEntries.filter(([, c]) => c.supported !== false).map(([k]) => k);
                    const unsupportedKeys = cfgEntries.filter(([, c]) => c.supported === false).map(([k]) => k);
                    const firstCfg = (cfgEntries.find(([, c]) => c.supported !== false) || cfgEntries[0] || [])[1];
                    const uphSummary = firstCfg
                      ? `理论 ${Number(firstCfg.theoretical_uph).toLocaleString()} · ${firstCfg.shift_hours}h产能 ${Math.round(firstCfg.actual_shift_cap / 1000)}k`
                      : '';
                    const procNote = (m.station === 'DB' || m.station === 'WB')
                      ? `<div style="font-size:11px;color:var(--muted)">支持：${supportedKeys.join(' / ') || '无'}${unsupportedKeys.length ? ` <span style="color:var(--red)">(不支持:${unsupportedKeys.join(',')})</span>` : ''}</div>`
                      : `<div style="font-size:12px;color:var(--muted)">资质：${m.qualified_packages.join(' / ')}</div>`;
                    const curBlock = isRun && rt.current_lot
                      ? `<div class="runtime-box">
                           <div style="display:flex;justify-content:space-between"><span>当前：<strong>${rt.current_lot}</strong></span><strong style="color:var(--accent)">${rt.progress_pct}%</strong></div>
                           <div class="runtime-progress"><div class="runtime-progress-fill" style="width:${rt.progress_pct}%"></div></div>
                           <div style="font-size:11px;color:var(--muted)">封装：${rt.current_package || '-'}</div>
                         </div>`
                      : `<div class="runtime-box" style="color:var(--muted)">当前在制：${isDown ? '设备故障/停机中' : '空闲待料'}</div>`;
                    const nextBlock = rt.next_lot
                      ? `<div style="font-size:12px;color:var(--ink-soft)">下一步：<strong>${rt.next_lot}</strong> <span style="color:var(--muted)">(${rt.next_start.slice(5, 16).replace('T', ' ')})</span></div>`
                      : `<div style="font-size:12px;color:var(--muted)">下一步：暂无排程批次</div>`;
                    return `
                      <div class="machine-card ${isDown ? 'down' : isRun ? 'running' : ''}">
                        <div style="display:flex;justify-content:space-between;align-items:center">
                          <strong style="font-size:15px">${m.id}</strong>
                          <span class="badge ${badgeCls}">${disp}</span>
                        </div>
                        ${procNote}
                        ${curBlock}
                        ${nextBlock}
                        <div style="font-size:11px;color:#3d5b66;background:#f4f8f9;padding:4px 8px;border-radius:6px">${uphSummary}</div>
                        <div style="display:flex;gap:6px;margin-top:auto">
                          <button class="btn btn-sm btn-outline" data-m-uph="${m.id}" style="flex:1">配置 UPH</button>
                          <button class="btn btn-sm btn-ghost" data-m-toggle="${m.id}" data-next="${isDown ? '可用' : '停机'}">
                            ${isDown ? '恢复' : '故障'}
                          </button>
                        </div>
                      </div>
                    `;
                  }).join('')}
                </div>
              </div>
            `;
          }).join('')}
        </div>
      </div>
    `;

    body.querySelectorAll('[data-st-filter]').forEach(btn => {
      btn.onclick = () => {
        state.machineStationFilter = btn.dataset.stFilter;
        renderMachinesView(body);
      };
    });
    body.querySelectorAll('[data-m-uph]').forEach(btn => {
      btn.onclick = () => openMachineUphModal(btn.dataset.mUph);
    });
    body.querySelectorAll('[data-m-toggle]').forEach(btn => {
      btn.onclick = async () => {
        try {
          await api('/api/v2/machines/status', {
            method: 'POST',
            body: JSON.stringify({ machine_id: btn.dataset.mToggle, status: btn.dataset.next }),
          });
          await refreshWorkspaceMeta();
          showToast(`设备 ${btn.dataset.mToggle} 已设为「${btn.dataset.next}」`);
          renderMachinesView(body);
        } catch (e) { showToast(e.message); }
      };
    });
  }

  // -------------------------------------------------------------------------
  // 5B. 换型矩阵独立页面
  // -------------------------------------------------------------------------
  function renderSetupMatrixView(body) {
    const pkgs = Object.keys(state.dataset.routings || {});
    const setupList = state.dataset.setup_matrix || [];
    const setupMap = new Map(setupList.map(x => [`${x.from}->${x.to}`, x.minutes]));

    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div><h2>封装切换换型矩阵 (Setup Matrix / 分钟)</h2><small>同机台切换不同封装规格时所需的洗机、换模与调机时间基准；可直接修改数值并重排</small></div>
          <button class="btn btn-primary" id="btn-save-setup-matrix">保存换型时间并重排</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>上一封装 \\ 下一封装</th>${pkgs.map(p => `<th>${p}</th>`).join('')}</tr></thead>
            <tbody>
              ${pkgs.map(pf => `
                <tr>
                  <td><strong>${pf}</strong></td>
                  ${pkgs.map(pt => pf === pt
                    ? '<td><span style="color:var(--muted)">0</span></td>'
                    : `<td><input type="number" min="0" max="600" class="setup-cell-inp" data-from="${pf}" data-to="${pt}" value="${setupMap.get(`${pf}->${pt}`) ?? 30}" style="width:76px;height:30px;padding:0 8px;border:1px solid var(--line);border-radius:6px;font-size:12px"> 分钟</td>`
                  ).join('')}
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;

    body.querySelector('#btn-save-setup-matrix').onclick = async () => {
      const items = Array.from(body.querySelectorAll('.setup-cell-inp')).map(inp => ({
        from: inp.dataset.from,
        to: inp.dataset.to,
        minutes: Number(inp.value || 0),
      }));
      try {
        await api('/api/v2/setup-matrix', {
          method: 'POST',
          body: JSON.stringify({ items }),
        });
        await runSchedule(state.selectedStrategy, '修改封装换型时间矩阵');
      } catch (e) { showToast(e.message); }
    };
  }

  function openMachineUphModal(machineId) {
    const m = (state.dataset.machines || []).find(x => x.id === machineId);
    if (!m) return;
    const cfgs = m.uph_configs || {};
    const keys = Object.keys(cfgs);
    let activeKey = keys[0];

    $('modal-backdrop').hidden = false;
    const renderForm = () => {
      const c = cfgs[activeKey];
      const isSup = c.supported !== false;
      $('modal-card').innerHTML = `
        <div class="card-head">
          <div><h2>⚙ 配置设备工艺与 UPH：${m.id}</h2><small>${m.station === 'DB' ? 'DB 设备按单芯/双芯配置' : m.station === 'WB' ? 'WB 设备按焊线1~6配置' : '按封装配置'}；可设为「不支持/不可用」</small></div>
          <button class="btn btn-sm btn-outline" id="uph-close">✕</button>
        </div>
        <div class="card-body">
          <div class="form-field">
            <label>${m.station === 'DB' ? 'DB 工艺类型' : m.station === 'WB' ? 'WB 焊线工艺' : '封装规格'}</label>
            <select id="uph-pkg-sel">
              ${keys.map(k => `<option value="${k}" ${k === activeKey ? 'selected' : ''}>${k}${cfgs[k].supported === false ? ' (当前不支持)' : ''}</option>`).join('')}
            </select>
          </div>
          <div class="form-field">
            <label>该设备对此工艺的支持状态</label>
            <select id="uph-supported">
              <option value="1" ${isSup ? 'selected' : ''}>支持生产（可用）</option>
              <option value="0" ${!isSup ? 'selected' : ''}>不支持 / 不可用（禁止排入该工艺）</option>
            </select>
          </div>
          <div class="grid-equal">
            <div class="form-field">
              <label>理论最大 UPH (只/小时)</label>
              <input id="uph-theo" type="number" value="${c.theoretical_uph}" ${!isSup ? 'disabled' : ''}>
            </div>
            <div class="form-field">
              <label>${c.shift_hours}小时实际产能 (只)</label>
              <input id="uph-cap" type="number" value="${c.actual_shift_cap}" ${!isSup ? 'disabled' : ''}>
            </div>
          </div>
          <label style="display:flex;align-items:center;gap:8px;font-size:13px;margin-bottom:16px;cursor:pointer">
            <input id="uph-apply-station" type="checkbox" style="width:auto;height:auto">
            <span>同步应用到同工站 (${m.station}) 全部设备</span>
          </label>
          <div style="display:flex;gap:10px;justify-content:flex-end">
            <button class="btn btn-outline" id="uph-cancel">取消</button>
            <button class="btn btn-primary" id="uph-save">保存并重新排产</button>
          </div>
        </div>
      `;
      const close = () => { $('modal-backdrop').hidden = true; };
      $('uph-close').onclick = close;
      $('uph-cancel').onclick = close;
      $('uph-pkg-sel').onchange = e => { activeKey = e.target.value; renderForm(); };
      $('uph-supported').onchange = e => {
        const sup = e.target.value === '1';
        $('uph-theo').disabled = !sup;
        $('uph-cap').disabled = !sup;
      };
      $('uph-save').onclick = async () => {
        const sup = $('uph-supported').value === '1';
        try {
          await api('/api/v2/machines/uph', {
            method: 'POST',
            body: JSON.stringify({
              machine_id: m.id,
              process_key: activeKey,
              supported: sup,
              theoretical_uph: Number($('uph-theo').value),
              actual_shift_cap: Number($('uph-cap').value),
              apply_to_station: $('uph-apply-station').checked,
            }),
          });
          close();
          await runSchedule(state.selectedStrategy, `调整设备 ${m.id} (${activeKey}) ${sup ? 'UPH产能' : '设为不支持'}`);
        } catch (e) { showToast(e.message); }
      };
    };
    renderForm();
  }

  // -------------------------------------------------------------------------
  // 6. 模拟沙箱与 MES 接入视图 (M1 & M8)
  // -------------------------------------------------------------------------
  function renderSandboxView(body) {
    const activeId = state.dataset.scenario_id;
    const mes = state.mesConfig || {};
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div><h2>本地演示场景沙箱 (Mock Sandbox)</h2><small>无需连接外部 MES，一键切换半导体封测典型业务场景；可导出当前场景原始数据集核对</small></div>
          <a class="btn btn-outline" href="/api/v2/dataset/export">导出当前模拟数据集 (.xlsx)</a>
        </div>
        <div class="card-body">
          <div class="scenario-grid">
            ${state.scenarios.map(s => `
              <div class="scenario-card ${s.id === activeId ? 'active' : ''}">
                <div>
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
                    <strong style="font-size:16px">${s.name}</strong>
                    <span class="badge ${s.id === activeId ? 'badge-teal' : 'badge-gray'}">${s.id === activeId ? '当前激活' : s.badge}</span>
                  </div>
                  <p style="font-size:13px;color:var(--muted);margin:0 0 12px">${s.description}</p>
                  <div style="display:flex;gap:6px;flex-wrap:wrap">
                    ${s.highlights.map(h => `<span class="badge badge-gray">${h}</span>`).join('')}
                  </div>
                </div>
                <button class="btn ${s.id === activeId ? 'btn-outline' : 'btn-primary'}" data-load-sc="${s.id}">
                  ${s.id === activeId ? '重新加载该场景' : '加载此演示场景'}
                </button>
              </div>
            `).join('')}
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <div>
            <h2>导入客户历史数据测试（BOM 表 + 订单表）</h2>
            <small>支持 .xls / .xlsx 格式；封装 SOT-23-13R 工序序列、设备台账、UPH 实际产能与设备状态自动沿用系统预设标准</small>
          </div>
          <button class="btn btn-outline" id="btn-load-customer-sample">一键加载 data/*.xls 示例数据</button>
        </div>
        <div class="card-body">
          <div class="grid-equal">
            <div class="form-field">
              <label>1. 请选择「BOM 列表」文件（如 BOM列表202601.xls）</label>
              <input id="imp-bom-file" type="file" accept=".xls,.xlsx" style="padding-top:6px">
              <small style="color:var(--muted);display:block;margin-top:4px">用于提取：产品代码、焊片数量（单/双芯工艺）、焊线线数（焊线1~6）</small>
            </div>
            <div class="form-field">
              <label>2. 请选择「订单列表」文件（如 订单列表202601订单.xls）</label>
              <input id="imp-ord-file" type="file" accept=".xls,.xlsx" style="padding-top:6px">
              <small style="color:var(--muted);display:block;margin-top:4px">用于提取：制造单号、产成品数量(K)、下单/发料时间、预期交货完成日期</small>
            </div>
          </div>
          <button class="btn btn-primary" id="btn-upload-customer-excel">上传两份表格并立即排产</button>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <div><h2>客户 MES 系统标准适配器配置（预留接口）</h2><small>客户购买落地后，在此配置 MES 服务地址与密钥即可从模拟模式无缝切换为实盘数据对接</small></div>
          <span class="badge badge-amber">当前：本地离线演示模式</span>
        </div>
        <div class="card-body">
          <div class="grid-equal">
            <div class="form-field">
              <label>数据源模式</label>
              <select id="mes-mode">
                <option value="mock" ${mes.mode !== 'mes' ? 'selected' : ''}>本地模拟沙箱 (演示/开发默认)</option>
                <option value="mes" ${mes.mode === 'mes' ? 'selected' : ''}>客户 MES HTTP API (已购系统交付对接)</option>
              </select>
            </div>
            <div class="form-field">
              <label>MES 接口基地址 (Base URL)</label>
              <input id="mes-url" type="text" value="${mes.base_url || ''}">
            </div>
          </div>
          <div class="form-field">
            <label>鉴权密钥 (X-APS-Token)</label>
            <input id="mes-token" type="password" placeholder="部署至客户现场后填写约定 Token" value="${mes.token || ''}">
          </div>
          <button class="btn btn-primary" id="btn-save-mes">保存适配器配置</button>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <div><h2>设备 UPH 自动采集接口（预留）</h2><small>支持后续对接现场 EAP / 数采网关 / MES 实时上报设备理论 UPH 与班次实际产能</small></div>
          <span class="badge badge-teal">POST /api/v2/machines/uph/collect</span>
        </div>
        <div class="card-body">
          <p style="font-size:13px;color:var(--muted);margin:0 0 12px">
            接口契约：接收 JSON <code>{ "source": "EAP-Gateway", "records": [{ "machine_id": "DB01", "process_key": "单芯工艺", "supported": true, "theoretical_uph": 45000, "actual_shift_cap": 300000 }] }</code>。
          </p>
          <button class="btn btn-outline" id="btn-test-uph-collect">模拟 EAP 推送测试采集</button>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-load-sc]').forEach(btn => {
      btn.onclick = async () => {
        setBusy(true);
        try {
          const res = await api('/api/v2/scenarios/load', {
            method: 'POST',
            body: JSON.stringify({ scenario_id: btn.dataset.loadSc }),
          });
          state.dataset = res.dataset;
          state.currentPlan = res.current_plan;
          state.impact = null;
          state.pinnedTaskIds.clear();
          state.manualOverrides = {};
          await refreshWorkspaceMeta();
          showToast(`已切换至「${res.dataset.scenario_name}」`);
          state.view = 'dashboard';
          render();
        } catch (e) { showToast(e.message); }
        finally { setBusy(false); }
      };
    });

    const toBase64 = file => new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(',')[1] || '');
      reader.onerror = () => reject(new Error('读取文件失败'));
      reader.readAsDataURL(file);
    });

    body.querySelector('#btn-load-customer-sample').onclick = async () => {
      setBusy(true);
      try {
        const res = await api('/api/v2/import/customer-excel', {
          method: 'POST',
          body: JSON.stringify({ use_sample_data: true }),
        });
        state.dataset = res.dataset;
        state.currentPlan = res.current_plan;
        state.impact = null;
        state.pinnedTaskIds.clear();
        state.manualOverrides = {};
        await refreshWorkspaceMeta();
        showToast(`已导入 ${res.imported_orders} 张客户制造单，生成 ${res.total_tasks} 条工序排程`);
        state.view = 'dashboard';
        render();
      } catch (e) { showToast(e.message); }
      finally { setBusy(false); }
    };

    body.querySelector('#btn-upload-customer-excel').onclick = async () => {
      const bomFile = body.querySelector('#imp-bom-file').files[0];
      const ordFile = body.querySelector('#imp-ord-file').files[0];
      if (!bomFile || !ordFile) {
        showToast('请先同时选择「BOM 列表」和「订单列表」两个文件');
        return;
      }
      setBusy(true);
      try {
        const [bom_b64, orders_b64] = await Promise.all([toBase64(bomFile), toBase64(ordFile)]);
        const res = await api('/api/v2/import/customer-excel', {
          method: 'POST',
          body: JSON.stringify({ bom_b64, orders_b64, label: `客户导入 (${ordFile.name})` }),
        });
        state.dataset = res.dataset;
        state.currentPlan = res.current_plan;
        state.impact = null;
        state.pinnedTaskIds.clear();
        state.manualOverrides = {};
        await refreshWorkspaceMeta();
        showToast(`已导入 ${res.imported_orders} 张制造单，生成 ${res.total_tasks} 条工序排程`);
        state.view = 'dashboard';
        render();
      } catch (e) { showToast(e.message); }
      finally { setBusy(false); }
    };

    body.querySelector('#btn-save-mes').onclick = async () => {
      try {
        const res = await api('/api/v2/mes/config', {
          method: 'POST',
          body: JSON.stringify({
            mode: body.querySelector('#mes-mode').value,
            base_url: body.querySelector('#mes-url').value,
            token: body.querySelector('#mes-token').value,
          }),
        });
        state.mesConfig = res.mes_config;
        updateHeaderAndSidebar();
        showToast(res.message);
      } catch (e) { showToast(e.message); }
    };

    body.querySelector('#btn-test-uph-collect').onclick = async () => {
      try {
        const res = await api('/api/v2/machines/uph/collect', {
          method: 'POST',
          body: JSON.stringify({
            source: 'EAP-Mock-Gateway',
            records: [
              { machine_id: 'DB01', process_key: '单芯工艺', supported: true, theoretical_uph: 45000, actual_shift_cap: 300000 },
              { machine_id: 'WB01', process_key: '焊线1', supported: true, theoretical_uph: 32900, actual_shift_cap: 345000 },
            ],
          }),
        });
        await refreshWorkspaceMeta();
        showToast(res.message);
      } catch (e) { showToast(e.message); }
    };
  }

  // -------------------------------------------------------------------------
  // 7. 排产方案归档与导出视图
  // -------------------------------------------------------------------------
  function renderPlansView(body) {
    const plans = state.savedPlans || [];
    body.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div><h2>已生成排产方案记录</h2><small>支持切换查看任意历史方案，或一键导出多 Sheet Excel 排产报表</small></div>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>方案名称</th><th>策略</th><th>OTD 准交率</th><th>Makespan</th><th>换型耗时</th><th>操作</th></tr></thead>
            <tbody>
              ${plans.map(p => `
                <tr>
                  <td><strong>${p.plan_name}</strong> ${state.currentPlan.plan_id === p.plan_id ? '<span class="badge badge-teal">当前</span>' : ''}</td>
                  <td>${p.strategy}</td>
                  <td>${p.kpis.otd_rate}%</td>
                  <td>${p.kpis.makespan_hours}h</td>
                  <td>${p.kpis.total_setup_hours}h</td>
                  <td style="display:flex;gap:6px">
                    ${state.currentPlan.plan_id !== p.plan_id ? `<button class="btn btn-sm btn-primary" data-restore-plan="${p.plan_id}">恢复此方案</button>` : ''}
                    <a class="btn btn-sm btn-outline" href="/api/v2/plans/${p.plan_id}/export">导出 Excel</a>
                  </td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;

    body.querySelectorAll('[data-restore-plan]').forEach(btn => {
      btn.onclick = async () => {
        setBusy(true);
        try {
          const res = await api('/api/v2/plans/restore', {
            method: 'POST',
            body: JSON.stringify({ plan_id: btn.dataset.restorePlan }),
          });
          state.dataset = res.dataset;
          state.currentPlan = res.plan;
          state.canUndo = Boolean(res.can_undo);
          state.impact = null;
          state.manualOverrides = {};
          await refreshWorkspaceMeta();
          showToast(`已恢复方案：${res.plan.plan_name}`);
          render();
        } catch (e) { showToast(e.message); }
        finally { setBusy(false); }
      };
    });
  }

  // -------------------------------------------------------------------------
  // 模态框：在制突发延迟 / 紧急插单 / 机台突发宕机 (M5)
  // -------------------------------------------------------------------------
  function openWipDelayModal(defaultLotId = null) {
    const wips = state.dataset.wip || [];
    if (!wips.length) {
      showToast('当前快照无在制 WIP 批次');
      return;
    }
    $('modal-backdrop').hidden = false;
    $('modal-card').innerHTML = `
      <div class="card-head"><h2>⏱ 提交在制单突发延迟异常</h2><button class="btn btn-sm btn-outline" id="m-close">✕</button></div>
      <div class="card-body">
        <div class="form-field">
          <label>选择出现异常的在制批次</label>
          <select id="wip-lot-sel">
            ${wips.map(w => `<option value="${w.lot_id}" ${w.lot_id === defaultLotId ? 'selected' : ''}>${w.lot_id} · ${w.machine} (${w.package} · 原预计 ${w.end_time.replace('T', ' ')})</option>`).join('')}
          </select>
        </div>
        <div class="form-field"><label>预计额外延迟时间 (分钟)</label><input id="wip-delay-min" type="number" value="50" min="1" max="1440"></div>
        <div class="form-field"><label>异常原因说明</label><input id="wip-delay-reason" type="text" value="在制机台微调/工艺异常延迟"></div>
        <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:18px">
          <button class="btn btn-outline" id="m-cancel">取消</button>
          <button class="btn btn-primary" id="m-submit">提交异常并重排评估影响</button>
        </div>
      </div>
    `;
    const close = () => { $('modal-backdrop').hidden = true; };
    $('m-close').onclick = close;
    $('m-cancel').onclick = close;
    $('m-submit').onclick = async () => {
      close();
      setBusy(true);
      try {
        const res = await api('/api/v2/reschedule/wip-delay', {
          method: 'POST',
          body: JSON.stringify({
            lot_id: $('wip-lot-sel').value,
            delay_minutes: Number($('wip-delay-min').value),
            reason: $('wip-delay-reason').value,
          }),
        });
        state.dataset = res.dataset;
        state.currentPlan = res.plan;
        state.impact = res.impact;
        await refreshWorkspaceMeta();
        showToast('在制延迟已记录并完成重排，请查看影响范围');
        render();
      } catch (e) { showToast(e.message); }
      finally { setBusy(false); }
    };
  }

  function openRushOrderModal() {
    const pkgs = Object.keys(state.dataset.routings || {});
    $('modal-backdrop').hidden = false;
    $('modal-card').innerHTML = `
      <div class="card-head"><h2>⚡ 模拟紧急插单重排</h2><button class="btn btn-sm btn-outline" id="m-close">✕</button></div>
      <div class="card-body">
        <div class="form-field"><label>封装工艺路线</label><select id="rush-pkg">${pkgs.map(p => `<option value="${p}">${p}</option>`).join('')}</select></div>
        <div class="grid-equal">
          <div class="form-field"><label>DB 固晶工艺</label><select id="rush-db"><option value="单芯工艺">单芯工艺</option><option value="双芯工艺">双芯工艺</option></select></div>
          <div class="form-field"><label>WB 焊线工艺</label><select id="rush-wb"><option value="焊线1">焊线1</option><option value="焊线2">焊线2</option><option value="焊线3">焊线3</option><option value="焊线4">焊线4</option><option value="焊线5" selected>焊线5</option><option value="焊线6">焊线6</option></select></div>
        </div>
        <div class="form-field"><label>插单数量 (只)</label><input id="rush-qty" type="number" value="100000" step="10000"></div>
        <div class="form-field"><label>期望交期 (距当前快照小时数)</label><input id="rush-due" type="number" value="26"></div>
        <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:18px">
          <button class="btn btn-outline" id="m-cancel">取消</button>
          <button class="btn btn-primary" id="m-submit">插单并执行重排</button>
        </div>
      </div>
    `;
    const close = () => { $('modal-backdrop').hidden = true; };
    $('m-close').onclick = close;
    $('m-cancel').onclick = close;
    $('m-submit').onclick = async () => {
      close();
      setBusy(true);
      try {
        const res = await api('/api/v2/reschedule/rush-order', {
          method: 'POST',
          body: JSON.stringify({
            package: $('rush-pkg').value,
            db_process: $('rush-db').value,
            wb_process: $('rush-wb').value,
            qty: Number($('rush-qty').value),
            due_hours: Number($('rush-due').value),
          }),
        });
        state.dataset = res.dataset;
        state.currentPlan = res.plan;
        state.impact = res.impact;
        await refreshWorkspaceMeta();
        showToast('紧急插单重排完成，已生成影响范围评估');
        render();
      } catch (e) { showToast(e.message); }
      finally { setBusy(false); }
    };
  }

  function openMachineDownModal() {
    const machines = (state.dataset.machines || []).filter(m => m.station !== 'TP');
    $('modal-backdrop').hidden = false;
    $('modal-card').innerHTML = `
      <div class="card-head"><h2>🔧 模拟机台突发宕机/恢复</h2><button class="btn btn-sm btn-outline" id="m-close">✕</button></div>
      <div class="card-body">
        <div class="form-field"><label>选择设备</label><select id="down-mid">${machines.map(m => `<option value="${m.id}">${m.id} (${m.station} · 当前:${m.status})</option>`).join('')}</select></div>
        <div class="form-field"><label>目标状态</label><select id="down-status"><option value="停机">突发故障停机</option><option value="可用">恢复正常可用</option></select></div>
        <div style="display:flex;gap:10px;justify-content:flex-end;margin-top:18px">
          <button class="btn btn-outline" id="m-cancel">取消</button>
          <button class="btn btn-primary" id="m-submit">应用并重排</button>
        </div>
      </div>
    `;
    const close = () => { $('modal-backdrop').hidden = true; };
    $('m-close').onclick = close;
    $('m-cancel').onclick = close;
    $('m-submit').onclick = async () => {
      close();
      setBusy(true);
      try {
        const res = await api('/api/v2/reschedule/machine-event', {
          method: 'POST',
          body: JSON.stringify({ machine_id: $('down-mid').value, status: $('down-status').value }),
        });
        state.dataset = res.dataset;
        state.currentPlan = res.plan;
        state.impact = res.impact;
        await refreshWorkspaceMeta();
        showToast('机台状态变更重排完成');
        render();
      } catch (e) { showToast(e.message); }
      finally { setBusy(false); }
    };
  }

  function openAssistantDrawer() {
    const k = state.currentPlan.kpis;
    $('drawer-backdrop').hidden = false;
    const drawer = $('detail-drawer');
    drawer.hidden = false;
    if (!state.chatHistory.length) {
      state.chatHistory.push({
        role: 'bot',
        text: `您好！我是本地智能排产助手，离线实时计算。\n当前方案「${state.currentPlan.plan_name}」准交率 ${k.otd_rate}%，瓶颈工站 ${k.bottleneck_station} (${k.bottleneck_util}%)。您可以直接提问或点击快捷问题：`,
      });
    }

    const renderChat = () => {
      drawer.innerHTML = `
        <div class="drawer-head">
          <div><strong>✦ 智能排产助手</strong><div style="font-size:12px;color:var(--muted)">实时读取沙箱数据与即时试算影响</div></div>
          <button class="btn btn-sm btn-outline" id="drawer-close">✕</button>
        </div>
        <div class="drawer-body" style="display:flex;flex-direction:column">
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px">
            <button class="btn btn-sm btn-ghost" data-q="哪些订单会逾期？为什么？">哪些订单会逾期？</button>
            <button class="btn btn-sm btn-ghost" data-q="如果 WB05 停机，影响多少订单？">试算 WB05 停机影响</button>
            <button class="btn btn-sm btn-ghost" data-q="当前瓶颈在哪里？怎么优化换型？">瓶颈与换型优化建议</button>
            <button class="btn btn-sm btn-ghost" data-q="当前在制和本周异常情况如何？">在制与本周异常</button>
          </div>
          <div class="chat-log" id="chat-log" style="flex:1;overflow-y:auto">
            ${state.chatHistory.map((m, idx) => `
              <div class="chat-msg ${m.role}">
                ${m.text}
                ${m.action ? `<div style="margin-top:8px"><button class="btn btn-sm btn-outline" data-act-view="${m.action.view}">${m.action.label} →</button></div>` : ''}
              </div>
            `).join('')}
          </div>
          <form id="ast-form" style="display:flex;gap:8px;margin-top:10px">
            <input id="ast-input" type="text" placeholder="输入问题，如：如果 DB02 停机影响多大？" style="flex:1;height:38px;padding:0 12px;border:1px solid var(--line);border-radius:8px">
            <button class="btn btn-primary" type="submit">提问</button>
          </form>
        </div>
      `;
      drawer.querySelector('#drawer-close').onclick = closeDrawer;
      $('drawer-backdrop').onclick = closeDrawer;
      const logEl = drawer.querySelector('#chat-log');
      logEl.scrollTop = logEl.scrollHeight;

      const ask = async q => {
        if (!q.trim()) return;
        state.chatHistory.push({ role: 'user', text: q });
        renderChat();
        try {
          const res = await api('/api/v2/assistant/ask', {
            method: 'POST',
            body: JSON.stringify({ question: q }),
          });
          state.chatHistory.push({ role: 'bot', text: res.answer, action: res.action });
        } catch (e) {
          state.chatHistory.push({ role: 'bot', text: '查询失败：' + e.message });
        }
        renderChat();
      };

      drawer.querySelectorAll('[data-q]').forEach(btn => {
        btn.onclick = () => ask(btn.dataset.q);
      });
      drawer.querySelectorAll('[data-act-view]').forEach(btn => {
        btn.onclick = () => { closeDrawer(); state.view = btn.dataset.actView; render(); };
      });
      drawer.querySelector('#ast-form').onsubmit = e => {
        e.preventDefault();
        const val = drawer.querySelector('#ast-input').value;
        ask(val);
      };
    };
    renderChat();
  }

  // 事件绑定
  document.querySelectorAll('.nav-item').forEach(btn => {
    btn.addEventListener('click', () => {
      state.view = btn.dataset.view;
      $('sidebar').classList.remove('open');
      render();
    });
  });
  $('mobile-menu-btn').addEventListener('click', () => $('sidebar').classList.toggle('open'));
  $('btn-quick-run').addEventListener('click', () => runSchedule(state.selectedStrategy));
  $('btn-undo-plan').addEventListener('click', undoLastChange);
  $('btn-wip-delay-modal').addEventListener('click', () => openWipDelayModal());
  $('btn-rush-modal').addEventListener('click', openRushOrderModal);
  $('btn-down-modal').addEventListener('click', openMachineDownModal);
  $('btn-export-excel').addEventListener('click', () => {
    if (state.currentPlan) window.location.href = `/api/v2/plans/${state.currentPlan.plan_id}/export`;
  });
  $('assistant-fab').addEventListener('click', openAssistantDrawer);

  init();
})();