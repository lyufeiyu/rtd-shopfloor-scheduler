"""计算单工站排程的汇总指标和逐设备利用率。

指标窗口从数据快照开始，到该工站最后一个新排任务完成。设备忙碌时间包含窗口内的
初始 WIP 和新排任务；等待时间和流动时间都以快照为共同起点。
"""

import pandas as pd


SUMMARY_COLUMNS = [
    'Makespan(小时)',
    '平均等待时间(分钟)',
    '最大等待时间(分钟)',
    '平均流动时间(分钟)',
    '平均加工时间(分钟)',
    '设备平均利用率(%)',
    '已排Job数',
    '未排Job数',
    '未排率(%)',
    'Throughput(Job/小时)',
    'Throughput(数量/小时)',
]


def _empty_summary(unscheduled_count):
    """返回没有已排任务时仍保持完整列结构的单行汇总。"""
    values = {
        'Makespan(小时)': 0,
        '平均等待时间(分钟)': 0,
        '最大等待时间(分钟)': 0,
        '平均流动时间(分钟)': 0,
        '平均加工时间(分钟)': 0,
        '设备平均利用率(%)': 0,
        '已排Job数': 0,
        '未排Job数': unscheduled_count,
        '未排率(%)': 100 if unscheduled_count else 0,
        'Throughput(Job/小时)': 0,
        'Throughput(数量/小时)': 0,
    }
    return pd.DataFrame([values], columns=SUMMARY_COLUMNS)


def _merge_intervals(intervals):
    """合并重叠或首尾相接的占用区间，避免重复计算忙碌时间。"""
    merged = []
    for start, finish in sorted(intervals, key=lambda interval: interval[0]):
        if not merged or start > merged[-1][1]:
            merged.append([start, finish])
        else:
            merged[-1][1] = max(merged[-1][1], finish)
    return merged


def _machine_intervals(machine, schedule, initial_wip, start_time, end_time):
    """收集一台设备在指标窗口内的 WIP 和新任务占用区间。"""
    intervals = []

    if not initial_wip.empty:
        machine_wip = initial_wip[initial_wip['machine'] == machine]
        for _, row in machine_wip.iterrows():
            start = max(pd.Timestamp(row['start_time']), start_time)
            finish = min(pd.Timestamp(row['finish_time']), end_time)
            if finish > start:
                intervals.append((start, finish))

    machine_schedule = schedule[schedule['设备'] == machine]
    for _, row in machine_schedule.iterrows():
        intervals.append((row['开始时间'], row['完成时间']))

    return intervals, machine_schedule


def _build_machine_metrics(
    machines,
    schedule,
    initial_wip,
    start_time,
    end_time,
    makespan_minutes,
):
    """计算每台候选设备的忙碌时间、利用率和新排任务数。"""
    rows = []
    for machine in machines:
        intervals, machine_schedule = _machine_intervals(
            machine,
            schedule,
            initial_wip,
            start_time,
            end_time,
        )
        busy_minutes = sum(
            (finish - start).total_seconds() / 60
            for start, finish in _merge_intervals(intervals)
        )
        utilization = (
            busy_minutes / makespan_minutes * 100 if makespan_minutes > 0 else 0
        )
        rows.append(
            {
                '设备': machine,
                '忙碌时间(分钟)': round(busy_minutes, 2),
                '利用率(%)': round(utilization, 2),
                '新排Job数': len(machine_schedule),
            }
        )
    return pd.DataFrame(rows)


def evaluate_schedule(result, start_time):
    """返回 ``(工站汇总指标, 逐设备指标)``。"""
    snapshot = pd.Timestamp(start_time)
    schedule = result['schedule'].copy()
    initial_wip = result['initial_wip'].copy()
    machines = result['machines']
    unscheduled = result['unscheduled_jobs']

    if schedule.empty:
        return _empty_summary(len(unscheduled)), pd.DataFrame()

    schedule['开始时间'] = pd.to_datetime(schedule['开始时间'])
    schedule['完成时间'] = pd.to_datetime(schedule['完成时间'])

    # Makespan：从共同快照到该工站最后一个新任务完成，而不是各任务加工时长之和。
    end_time = schedule['完成时间'].max()
    makespan_minutes = (end_time - snapshot).total_seconds() / 60
    makespan_hours = makespan_minutes / 60

    # 等待时间和流动时间都使用 RTD 快照作为共同释放时刻。
    waiting_minutes = (
        schedule['开始时间'] - snapshot
    ).dt.total_seconds() / 60
    flow_minutes = (
        schedule['完成时间'] - snapshot
    ).dt.total_seconds() / 60

    machine_metrics = _build_machine_metrics(
        machines,
        schedule,
        initial_wip,
        snapshot,
        end_time,
        makespan_minutes,
    )
    average_utilization = (
        machine_metrics['利用率(%)'].mean() if not machine_metrics.empty else 0
    )

    scheduled_count = len(schedule)
    unscheduled_count = len(unscheduled)
    total_count = scheduled_count + unscheduled_count
    unscheduled_rate = (
        unscheduled_count / total_count * 100 if total_count else 0
    )
    job_throughput = (
        scheduled_count / makespan_hours if makespan_hours > 0 else 0
    )
    quantity_throughput = (
        schedule['数量'].sum() / makespan_hours if makespan_hours > 0 else 0
    )

    summary = pd.DataFrame(
        [
            {
                'Makespan(小时)': round(makespan_hours, 2),
                '平均等待时间(分钟)': round(waiting_minutes.mean(), 2),
                '最大等待时间(分钟)': round(waiting_minutes.max(), 2),
                '平均流动时间(分钟)': round(flow_minutes.mean(), 2),
                '平均加工时间(分钟)': round(schedule['加工时间(分钟)'].mean(), 2),
                '设备平均利用率(%)': round(average_utilization, 2),
                '已排Job数': scheduled_count,
                '未排Job数': unscheduled_count,
                '未排率(%)': round(unscheduled_rate, 2),
                'Throughput(Job/小时)': round(job_throughput, 2),
                'Throughput(数量/小时)': round(quantity_throughput, 2),
            }
        ],
        columns=SUMMARY_COLUMNS,
    )
    return summary, machine_metrics
