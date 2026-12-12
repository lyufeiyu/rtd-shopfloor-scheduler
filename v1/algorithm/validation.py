"""独立核验最终排程是否满足当前已经实现的硬约束。

校验器不调用解码器，也不信任排程结果自带的加工时间。它使用输入数据重新核对任务、
设备、数量和区间，因此可以发现导出或后处理阶段篡改结果的问题。
"""

import math

import pandas as pd

from data_contract import BLOCKED


DURATION_DISPLAY_TOLERANCE_MINUTES = 0.005001
DURATION_TIMESTAMP_TOLERANCE_MINUTES = 1e-6


def _validate_task_conservation(pending, schedule, unscheduled):
    """每个输入任务必须且只能出现在已排或未排集合中的一个。"""
    if pending['job_id'].duplicated().any():
        raise RuntimeError('输入任务标识重复')

    expected_ids = set(pending['job_id'])
    scheduled_ids = set(schedule['job_id'])
    unscheduled_ids = set(unscheduled['job_id'])
    has_duplicate_placement = bool(scheduled_ids & unscheduled_ids)
    has_wrong_membership = (scheduled_ids | unscheduled_ids) != expected_ids
    has_wrong_count = len(schedule) + len(unscheduled) != len(expected_ids)

    if has_duplicate_placement or has_wrong_membership or has_wrong_count:
        raise RuntimeError('任务守恒校验失败')


def _validate_machine_eligibility(row, job, data):
    """核对结果设备是否存在、可用，并属于任务路线候选。"""
    machine_name = row['设备']
    machine = data['machines'].get(machine_name)
    route_machines = data['routes'].get(
        (job['工艺路线'], job['下一工站']), []
    )
    if (
        machine is None
        or machine['status'] in BLOCKED
        or machine_name not in job['_allowed']
        or machine_name not in route_machines
    ):
        raise RuntimeError('设备硬约束校验失败')
    return machine


def _validate_job_identity(row, job):
    """核对排程行没有被错误关联到其他批次、路线或工站。"""
    if (
        row['工站'] != job['下一工站']
        or row['工艺路线'] != job['工艺路线']
        or row['制造单号'] != job['制造单号']
        or row['批次'] != job['批次']
    ):
        raise RuntimeError('任务工站或标识校验失败')


def _validated_quantity_and_duration(row, job, machine):
    """将数值转成有限浮点数，并重新计算理论加工时长。"""
    try:
        quantity = float(row['数量'])
        reported_uph = float(row['UPH'])
        reported_duration = float(row['加工时间(分钟)'])
        expected_quantity = float(job['数量'])
        expected_uph = float(machine['uph'])
    except (ValueError, TypeError) as exc:
        raise RuntimeError('数量或产能校验失败') from exc

    numbers = (
        quantity,
        reported_uph,
        reported_duration,
        expected_quantity,
        expected_uph,
    )
    if (
        not all(math.isfinite(value) for value in numbers)
        or quantity <= 0
        or reported_uph <= 0
        or expected_uph <= 0
        or quantity != expected_quantity
        or reported_uph != expected_uph
    ):
        raise RuntimeError('数量或产能校验失败')

    expected_minutes = expected_quantity / expected_uph * 60
    return reported_duration, expected_minutes


def _validate_task_times(row, snapshot, reported_duration, expected_minutes):
    """核对时间顺序，以及时间戳时长和展示时长是否匹配理论值。"""
    start = pd.Timestamp(row['开始时间'])
    finish = pd.Timestamp(row['完成时间'])
    if pd.isna(start) or pd.isna(finish) or finish <= start or start < snapshot:
        raise RuntimeError('任务时间顺序校验失败')

    actual_minutes = (finish - start).total_seconds() / 60
    timestamps_match = math.isclose(
        actual_minutes,
        expected_minutes,
        rel_tol=1e-9,
        abs_tol=DURATION_TIMESTAMP_TOLERANCE_MINUTES,
    )
    display_matches = (
        abs(reported_duration - expected_minutes)
        <= DURATION_DISPLAY_TOLERANCE_MINUTES
    )
    if not timestamps_match or not display_matches:
        raise RuntimeError('加工时长校验失败')
    return start, finish


def _validate_no_downtime_overlap(start, finish, machine):
    """任务不能与设备的任何维修/不可用区间相交。"""
    for unavailable_start, unavailable_end in machine['downtimes']:
        if start < unavailable_end and finish > unavailable_start:
            raise RuntimeError('维修时间冲突')


def _validate_no_wip_overlap(start, finish, machine_name, occupancy):
    """任务不能与同设备的初始 WIP 估算占用相交。"""
    machine_wip = occupancy[occupancy['machine'] == machine_name]
    overlaps = any(
        start < wip.finish_time and finish > wip.start_time
        for wip in machine_wip.itertuples()
    )
    if overlaps:
        raise RuntimeError('WIP 占用冲突')


def _validate_scheduled_rows(data, schedule, occupancy):
    """逐行核对排程，并收集每台设备的新任务区间。"""
    jobs_by_id = data['pending'].set_index('job_id')
    intervals_by_machine = {}

    for _, row in schedule.iterrows():
        job = jobs_by_id.loc[row['job_id']]
        machine = _validate_machine_eligibility(row, job, data)
        _validate_job_identity(row, job)
        reported_duration, expected_minutes = _validated_quantity_and_duration(
            row, job, machine
        )
        start, finish = _validate_task_times(
            row,
            data['snapshot'],
            reported_duration,
            expected_minutes,
        )
        _validate_no_downtime_overlap(start, finish, machine)
        _validate_no_wip_overlap(start, finish, row['设备'], occupancy)
        intervals_by_machine.setdefault(row['设备'], []).append((start, finish))

    return intervals_by_machine


def _validate_machine_overlaps(intervals_by_machine):
    """同一物理设备上的新任务不能因跨工站汇总而发生重叠。"""
    for periods in intervals_by_machine.values():
        periods.sort()
        has_overlap = any(
            previous[1] > following[0]
            for previous, following in zip(periods, periods[1:])
        )
        if has_overlap:
            raise RuntimeError('跨工站设备时间重叠')


def validate_result(data, schedule, unscheduled, occupancy):
    """核验任务守恒、设备资格、加工时长、维修/WIP及设备时间冲突。"""
    _validate_task_conservation(data['pending'], schedule, unscheduled)
    intervals_by_machine = _validate_scheduled_rows(data, schedule, occupancy)
    _validate_machine_overlaps(intervals_by_machine)
