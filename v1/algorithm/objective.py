"""模拟退火使用的目标函数。

当前目标沿用原算法权重，并不表示完整业务目标：它没有固定生产窗口、订单交期、
调机时间或物料约束。拆成独立模块后，后续可以在同一位置讨论和替换评分口径。
"""

import pandas as pd


WEIGHTS = {
    'makespan_minutes': 1.0,
    'average_wait_minutes': 0.5,
    'new_workload_std_minutes': 0.2,
    'unscheduled_count': 100_000.0,
}

EMPTY_SCHEDULE_SCORE = 1e12


def score_schedule(result, current_time):
    """返回 ``(总分, 分项)``；分数越小越好。

    totalscore = 1*makespan_minutes + 0.5*average_wait_minutes + 0.2*new_workload_std_minutes + 100000*unscheduled_count
    
    - ``makespan_minutes``：快照到最后一个新任务完工的分钟数；
    - ``average_wait_minutes``：新任务从快照到开工的平均等待时间；
    - ``new_workload_std_minutes``：当前工站设备的新任务加工时长标准差，不含 WIP；
    - ``unscheduled_count``：未排任务数，当前惩罚远高于其他分项。
    """
    # ------------------ 1. 初始化目标分项容器与未排惩罚项（最高优先级惩罚） ------------------
    # 提取排产明细表，默认重置所有分项为 0.0，并直接统计未排任务数（未排项惩罚权重极高，驱动算法优先把单排满）
    schedule = result['schedule']
    components = {name: 0.0 for name in WEIGHTS}
    components['unscheduled_count'] = float(len(result['unscheduled_jobs']))

    # ------------------ 2. 全空方案边界防护 ------------------
    # 若本工站所有任务均因约束冲突未能排入甘特图，直接返回预设的大额惩罚常数兜底
    if schedule.empty:
        return EMPTY_SCHEDULE_SCORE, components

    # ------------------ 3. 效率与周转软约束：完工跨度与平均等待时长 ------------------
    # 评估产线通量：计算从快照点到全站清零的最大完工跨度（Makespan），以及工单滞留积压的平均等待时间
    snapshot = pd.Timestamp(current_time)
    components['makespan_minutes'] = (
        schedule['完成时间'].max() - snapshot
    ).total_seconds() / 60
    components['average_wait_minutes'] = (
        (schedule['开始时间'] - snapshot).dt.total_seconds() / 60
    ).mean()

    # ------------------ 4. 产线负荷均衡软约束：机台工时标准差 ------------------
    # 按设备汇总新排任务加工耗时，补齐 0 负荷空闲机台并计算总体标准差，抑制机台忙闲不均
    workload = (
        schedule.groupby('设备')['加工时间(分钟)']
        .sum()
        .reindex(result['machines'], fill_value=0)
    )
    components['new_workload_std_minutes'] = workload.std(ddof=0)
    components = {name: float(value) for name, value in components.items()}

    # ------------------ 5. 差异化加权求和与多目标集成 ------------------
    # 按预设权重字典 WEIGHTS 对各软约束指标线性加权求和，输出用于模拟退火搜索寻优的单一标量得分
    total_score = sum(
        WEIGHTS[name] * value for name, value in components.items()
    )
    return total_score, components
