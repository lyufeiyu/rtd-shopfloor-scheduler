"""把一个工站的任务顺序解码为具体设备和起止时间。

上层策略只决定 ``job_order``。本模块负责执行共同的硬约束：设备资格、设备状态、
WIP 占用、维修区间以及同一设备上的任务不重叠。设备选择采用 ECT（最早完成时间）。
"""

import numpy as np
import pandas as pd

from data_contract import BLOCKED


SCHEDULE_COLUMNS = [
    'job_id',
    '制造单号',
    '批次',
    '优先级',
    '工艺路线',
    '工站',
    '数量',
    '设备',
    'UPH',
    '开始时间',
    '完成时间',
    '加工时间(分钟)',
]

WIP_COLUMNS = ['machine', 'route', 'quantity', 'start_time', 'finish_time']


def initial_occupancy(wip_df, machine_uph, current_time):
    """根据 WIP 估算每台设备在快照之后的最早可用时间。

    现有数据没有“剩余数量”，所以先用 ``数量 / UPH`` 估算完整加工时间，再扣除
    已经过的时间。为了防止历史投产时间误差导致设备被立即释放，至少保留完整加工
    时间的 10%。同一设备存在多条 WIP 时按投产时间顺序串行占用。

    返回 ``(machine_ready, occupancy_frame)``：前者供解码器快速查询，后者保留
    每段估算占用，供结果校验、指标和甘特图使用。
    """
    # ------------------ 1. 初始化基准时钟与设备就绪时间 ------------------
    # 将快照时间作为全局时间零点，默认所有设备在这个时刻都是立即可用的
    snapshot = pd.Timestamp(current_time)
    machine_ready = {machine: snapshot for machine in machine_uph}
    occupancy_rows = []

    # ------------------ 2. 遍历并按先来后到处理在制工单 ------------------
    # 按实际投产时间从早到晚排序，保证同一机台上的多道在制工序按真实时序排队
    for _, wip in wip_df.sort_values('投产时间').iterrows(): #升序排列.8点在上，9点在下
        machine = wip['设备']
        uph = machine_uph.get(machine, 0)
        if uph <= 0:
            # 无有效产能就无法估算结束时间；数据层已经为这种情况给出警告。
            continue

        # ------------------ 3. 动态估算剩余加工时长 ------------------
        # 先算总工时并扣减已加工时间，同时强制保底 10% 工时以防数据延迟导致机台提前释放
        full_duration = float(wip['数量']) / uph * 60
        elapsed = max(
            0,
            (snapshot - wip['投产时间']).total_seconds() / 60,
        )
        remaining = max(full_duration - elapsed, full_duration * 0.1)

        # ------------------ 4. 推算占用时间段并更新机台可用时刻 ------------------
        # 确定在制任务的有效开工与完工时间，并将设备的空闲时刻推迟到该任务完工
        start = max(snapshot, machine_ready[machine], wip['投产时间'])
        finish = start + pd.Timedelta(minutes=remaining)
        machine_ready[machine] = finish
        occupancy_rows.append(
            {
                'machine': machine,
                'route': wip['工艺路线'],
                'quantity': wip['数量'],
                'start_time': start,
                'finish_time': finish,
            }
        )

    # ------------------ 5. 整理并输出初始状态 ------------------
    # 将每段占用明细转为标准 DataFrame，与每台设备的最终空闲时刻字典一同返回
    occupancy = pd.DataFrame(occupancy_rows, columns=WIP_COLUMNS)
    return machine_ready, occupancy


def _station_jobs(pending_df, station):
    """取出当前工站任务，并确保每条任务有稳定的 ``job_id``。"""
    jobs = pending_df[pending_df['下一工站'] == station].copy().reset_index(drop=True)
    if 'job_id' not in jobs:
        jobs['job_id'] = [
            f"{row['制造单号']}#{row['批次']}" for _, row in jobs.iterrows()
        ]
    return jobs


def _validate_job_order(job_order, job_count):
    """确认策略给出的顺序恰好包含每个任务一次。"""
    expected = list(range(job_count))
    if len(job_order) != job_count or sorted(job_order) != expected:
        raise ValueError('job_order 必须恰好包含每个待排任务一次。')


def _station_machines(station_equipment_map, machine_uph, station):
    """保留当前工站已登记且 UPH 为正的设备，并按首次出现顺序去重。"""
    configured = station_equipment_map.get(station, [])
    return list(
        dict.fromkeys(
            machine
            for machine in configured
            if machine in machine_uph and machine_uph[machine] > 0
        )
    )


def _assignment_matrices(jobs, machines, route_equipment_map, machine_uph, station):
    """建立静态可加工矩阵和对应加工时间矩阵。

    ``base_assignment[i, j] == 1`` 表示任务 i 的产品/路线约束允许使用设备 j；
    ``processing_time[i, j]`` 是该组合的加工分钟数。WIP、维修和当前状态属于动态
    时间约束，不在这里处理。
    """
    machine_index = {machine: index for index, machine in enumerate(machines)}
    base_assignment = np.zeros((len(jobs), len(machines)), dtype=int)
    processing_time = np.full((len(jobs), len(machines)), np.inf)

    for job_index, job in jobs.iterrows():
        allowed = job.get(
            '_allowed',
            route_equipment_map.get((job['工艺路线'], station), []),
        )
        for machine in allowed:
            if machine not in machine_index:
                continue
            machine_index_value = machine_index[machine]
            base_assignment[job_index, machine_index_value] = 1
            processing_time[job_index, machine_index_value] = (
                job['数量'] / machine_uph[machine] * 60
            )

    return base_assignment, processing_time


def _apply_initial_machine_constraints(
    machines,
    machine_ready,
    machine_status,
    machine_unavailable,
    snapshot,
):
    """应用快照时刻的维修占用，并找出状态上完全禁用的设备。"""
    disabled_machines = set()

    for machine in machines:
        status = machine_status.get(machine, '未知')
        unavailable_periods = sorted(
            machine_unavailable.get(machine, []), key=lambda period: period[0]
        )

        # 当前正处于某个维修区间时，设备至少要等到该区间结束。
        active_periods = [
            (start, end)
            for start, end in unavailable_periods
            if start <= snapshot < end
        ]
        if active_periods:
            machine_ready[machine] = max(
                machine_ready[machine],
                max(end for _, end in active_periods),
            )

        # 维护区间不代表故障状态已经确认恢复。状态被禁用时，本次排产始终不用它。
        if status in BLOCKED:
            disabled_machines.add(machine)

    return disabled_machines


def _overlaps_any(start, finish, periods):
    """判断半开任务区间 ``[start, finish)`` 是否与任一不可用区间相交。"""
    return any(start < unavailable_end and finish > unavailable_start
               for unavailable_start, unavailable_end in periods)


def _initial_assignment_matrix(
    base_assignment,
    processing_time,
    machines,
    machine_ready,
    disabled_machines,
    machine_unavailable,
    snapshot,
):
    """计算快照时刻可以立即开工的 Job-Machine 组合，仅用于诊断展示。"""
    initial_assignment = np.zeros_like(base_assignment)

    for job_index in range(base_assignment.shape[0]):
        for machine_index, machine in enumerate(machines):
            if base_assignment[job_index, machine_index] == 0:
                continue
            if machine in disabled_machines or machine_ready[machine] > snapshot:
                continue

            process_minutes = float(processing_time[job_index, machine_index])
            finish = snapshot + pd.Timedelta(minutes=process_minutes)
            if not _overlaps_any(
                snapshot,
                finish,
                machine_unavailable.get(machine, []),
            ):
                initial_assignment[job_index, machine_index] = 1

    return initial_assignment


def _earliest_non_conflicting_start(ready_time, process_minutes, periods):
    """从设备释放时刻向后移动，找到第一个不穿过维修区间的开始时间。"""
    start = ready_time
    sorted_periods = sorted(periods, key=lambda period: period[0])

    while True:
        finish = start + pd.Timedelta(minutes=process_minutes)
        conflict = next(
            (
                (unavailable_start, unavailable_end)
                for unavailable_start, unavailable_end in sorted_periods
                if start < unavailable_end and finish > unavailable_start
            ),
            None,
        )
        if conflict is None:
            return start
        start = conflict[1]


def _best_machine_candidate(
    job_index,
    machines,
    base_assignment,
    processing_time,
    machine_ready,
    disabled_machines,
    machine_unavailable,
    snapshot,
    planning_horizon_end=None,
):
    """为一个任务选择 ECT 最小的设备，返回完成/开始/时长/设备下标。"""
    candidates = []
    for machine_index, machine in enumerate(machines):
        if base_assignment[job_index, machine_index] == 0:
            continue
        if machine in disabled_machines:
            continue

        process_minutes = float(processing_time[job_index, machine_index])
        ready_time = max(snapshot, machine_ready[machine])
        start = _earliest_non_conflicting_start(
            ready_time,
            process_minutes,
            machine_unavailable.get(machine, []),
        )
        finish = start + pd.Timedelta(minutes=process_minutes)
        if (
            planning_horizon_end is not None
            and finish > planning_horizon_end
        ):
            continue
        candidates.append((finish, start, process_minutes, machine_index))

    if not candidates:
        return None

    # 平局时依次比较开始时间、加工时长；再平局则保留设备列表中的先后顺序。
    return min(candidates, key=lambda candidate: candidate[:3])


def _schedule_jobs(
    jobs,
    job_order,
    machines,
    machine_uph,
    base_assignment,
    processing_time,
    machine_ready,
    disabled_machines,
    machine_unavailable,
    station,
    snapshot,
    planning_horizon_end=None,
):
    """按照给定任务顺序依次选择 ECT 设备，返回排程记录和未排任务下标。"""
    schedule_rows = []
    unscheduled_indices = []
    horizon_blocked_indices = []

    for job_index in job_order:
        job = jobs.iloc[job_index]
        candidate = _best_machine_candidate(
            job_index,
            machines,
            base_assignment,
            processing_time,
            machine_ready,
            disabled_machines,
            machine_unavailable,
            snapshot,
            planning_horizon_end,
        )
        if candidate is None:
            unscheduled_indices.append(job_index)
            if planning_horizon_end is not None:
                has_eligible_machine = any(
                    base_assignment[job_index, machine_index] == 1
                    and machine not in disabled_machines
                    for machine_index, machine in enumerate(machines)
                )
                if has_eligible_machine:
                    horizon_blocked_indices.append(job_index)
            continue

        finish, start, process_minutes, machine_index = candidate
        machine = machines[machine_index]
        schedule_rows.append(
            {
                'job_id': job['job_id'],
                '制造单号': job['制造单号'],
                '批次': job['批次'],
                '优先级': job['优先级'],
                '工艺路线': job['工艺路线'],
                '工站': station,
                '数量': job['数量'],
                '设备': machine,
                'UPH': machine_uph[machine],
                '开始时间': start,
                '完成时间': finish,
                '加工时间(分钟)': round(process_minutes, 2),
            }
        )
        machine_ready[machine] = finish

    return schedule_rows, unscheduled_indices, horizon_blocked_indices


def _unscheduled_reason(
    job,
    station,
    machines,
    disabled_machines,
    route_equipment_map,
    horizon_blocked=False,
):
    """根据静态设备集合说明一个任务为什么没有候选设备。"""
    configured = route_equipment_map.get((job['工艺路线'], station), [])
    valid = [machine for machine in configured if machine in machines]
    disabled = [machine for machine in valid if machine in disabled_machines]

    if horizon_blocked:
        reason = '超过一周排产窗口，无法在本周期内完成'
    elif not configured:
        reason = '工艺路线-工站没有配置设备'
    elif not valid:
        reason = '配置设备不在工站设备表或缺少UPH'
    elif len(disabled) == len(valid):
        reason = '可加工设备均被当前状态禁用，需确认恢复后更新设备表'
    elif job.get('_excluded'):
        reason = '；'.join(sorted(set(job['_excluded'].values())))
    else:
        reason = '其他设备约束'

    return configured, valid, reason


def _build_unscheduled_reasons(
    jobs,
    unscheduled_indices,
    station,
    machines,
    disabled_machines,
    route_equipment_map,
    verbose,
    horizon_blocked_indices=None,
):
    """生成可导出的未排原因表。"""
    rows = []
    horizon_blocked_indices = set(horizon_blocked_indices or [])
    for job_index in unscheduled_indices:
        job = jobs.iloc[job_index]
        configured, valid, reason = _unscheduled_reason(
            job,
            station,
            machines,
            disabled_machines,
            route_equipment_map,
            horizon_blocked=job_index in horizon_blocked_indices,
        )
        if verbose:
            print(f'[排产-未排] {job["job_id"]} | {station} | {reason}', flush=True)

        rows.append(
            {
                'job_id': job['job_id'],
                '工艺路线': job['工艺路线'],
                '工站': station,
                '工艺路线配置设备': ','.join(configured),
                '有效设备': ','.join(valid),
                '未排原因': reason,
            }
        )
    return pd.DataFrame(rows)


def decode_schedule(
    pending_df,
    route_equipment_map,
    station_equipment_map,
    machine_uph,
    machine_status,
    machine_unavailable,
    wip_df,
    station,
    current_time,
    job_order,
    verbose=True,
    planning_horizon_end=None,
):
    """将当前工站的任务顺序解码成完整排程结果。

    ``job_order`` 使用当前工站任务表的行下标，必须恰好包含每个任务一次。函数不会
    改变策略顺序，只为每个任务选择最早完成的合法设备。没有待排任务时沿用旧接口，
    返回 ``None``。
    """
    # ------------------ 1. 时基对齐与任务全量校验 ------------------
    # 锁定时间零点快照，校验传入的任务序列是否完备且无重漏（任务守恒）
    snapshot = pd.Timestamp(current_time)
    jobs = _station_jobs(pending_df, station)
    if jobs.empty:
        return None
    _validate_job_order(job_order, len(jobs))

    # ------------------ 2. 静态物理约束矩阵构建（硬约束一票否决） ------------------
    # 过滤出当前工站且 UPH>0 的有效机台；生成初始指派矩阵与加工耗时矩阵
    # 【处理约束】：工艺路线匹配约束、物理限制（大芯片/双芯片等黑白名单）；不合规位置直接标记为 0（不可选）
    machines = _station_machines(station_equipment_map, machine_uph, station)
    base_assignment, processing_time = _assignment_matrices(
        jobs,
        machines,
        route_equipment_map,
        machine_uph,
        station,
    )

    # ------------------ 3. 初始在制机台占用时空路障（WIP 硬约束） ------------------
    # 调取在制工单推导出的设备完工时刻，设定每台机台在快照后的最早可用时间
    # 【处理约束】：单机台单任务独占约束；严禁向过去排产，新任务绝对不可覆盖或插队现场正在加工的半成品
    all_machine_ready, all_wip = initial_occupancy(wip_df, machine_uph, snapshot)
    machine_ready = {machine: all_machine_ready[machine] for machine in machines}
    station_wip = all_wip[all_wip['machine'].isin(machines)]


    # ------------------ 4. 故障与检修不可用窗口裁剪（动态环境硬约束） ------------------
    # 剔除报修/停机机台，结合维修日历与前序工站占用的共享设备日历，动态修正可用性
    # 【处理约束】：设备维护保养（PM）窗口避让、设备故障状态屏蔽、跨工站共享设备时空冲突规避
    disabled_machines = _apply_initial_machine_constraints(
        machines,
        machine_ready,
        machine_status,
        machine_unavailable,
        snapshot,
    )
    initial_assignment = _initial_assignment_matrix(
        base_assignment,
        processing_time,
        machines,
        machine_ready,
        disabled_machines,
        machine_unavailable,
        snapshot,
    )

    # ------------------ 5. 确定性贪心时空装箱（最早完工时间决策规则） ------------------
    # 严格按照 job_order 的时序依次扫描可用机台，寻找能够“最早完工”且不撞车合法时段排入
    # 【处理约束】：无法找到合规时间窗或缺乏机台资格的任务被踢出，索引记录到 unscheduled_indices
    (
        schedule_rows,
        unscheduled_indices,
        horizon_blocked_indices,
    ) = _schedule_jobs(
        jobs,
        job_order,
        machines,
        machine_uph,
        base_assignment,
        processing_time,
        machine_ready,
        disabled_machines,
        machine_unavailable,
        station,
        snapshot,
        planning_horizon_end,
    )

    # ------------------ 6. 未排任务归因与硬约束冲突沉淀 ------------------
    # 对未排上的工单生成详细的物理拦截原因（如：无可用设备、全被维修占用、芯片尺寸超限等）
    schedule = pd.DataFrame(schedule_rows, columns=SCHEDULE_COLUMNS)
    unscheduled_jobs = jobs.iloc[sorted(unscheduled_indices)].copy()
    unscheduled_reasons = _build_unscheduled_reasons(
        jobs,
        unscheduled_indices,
        station,
        machines,
        disabled_machines,
        route_equipment_map,
        verbose,
        horizon_blocked_indices,
    )

    # ------------------ 7. 打包工站级解码数据实体 ------------------
    # 汇总输出排程结果、占用状态及未排工单，准备交付打分模块评估软约束
    return {
        'jobs': jobs,
        'machines': machines,
        'initial_wip': station_wip.reset_index(drop=True),
        'initial_assignment_matrix': pd.DataFrame(
            initial_assignment,
            index=jobs['job_id'],
            columns=machines,
        ),
        'processing_time_matrix': pd.DataFrame(
            processing_time,
            index=jobs['job_id'],
            columns=machines,
        ),
        'schedule': schedule,
        'unscheduled_jobs': unscheduled_jobs,
        'unscheduled_reasons': unscheduled_reasons,
        'machine_busy_until': machine_ready,
        'disabled_machines': disabled_machines,
    }
