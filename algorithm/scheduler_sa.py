"""在同优先级任务内部使用模拟退火搜索更好的任务顺序。

模拟退火只改变 ``job_order``，所有设备资格和时间约束仍由 ``decoder`` 统一执行。
当前邻域不会跨优先级移动任务，因此高优先级组始终排在低优先级组之前。
"""

import random
import time

import numpy as np
import pandas as pd

from decoder import decode_schedule
from objective import score_schedule
from scheduler_heuristic import initial_job_order


SWAP_PROBABILITY = 0.7
SCORE_IMPROVEMENT_EPSILON = 1e-9


def _validate_parameters(
    cooling_rate,
    min_temperature,
    iterations_per_temp,
    max_seconds,
    max_iterations,
):
    """尽早拒绝会使搜索无法正常终止或没有意义的参数。"""
    if max_seconds is not None and max_seconds < 0:
        raise ValueError('max_seconds 必须非负或为 None。')
    if max_iterations is not None and (
        not isinstance(max_iterations, int) or max_iterations < 0
    ):
        raise ValueError('max_iterations 必须为非负整数或 None。')
    if not 0 < cooling_rate < 1:
        raise ValueError('退火参数无效。')
    if min_temperature <= 0 or iterations_per_temp <= 0:
        raise ValueError('退火参数无效。')


def _decode_and_score(
    solution,
    pending_df,
    route_equipment_map,
    station_equipment_map,
    machine_uph,
    machine_status,
    machine_unavailable,
    wip_df,
    station,
    current_time,
    planning_horizon_end,
):
    """把任务排列解码成可行排程，并返回统一目标函数分数。"""
    # ------------------ 1. 无日志静默解码（硬约束执行层） ------------------
    # 在迭代搜索过程中高频调用解码器，静默模式（verbose=False）避免日志刷屏拖慢算法速度
    # 经过这一步后，所有不满足硬约束的任务已经被踢到了 result['unscheduled_jobs']
    result = decode_schedule(
        pending_df,
        route_equipment_map,
        station_equipment_map,
        machine_uph,
        machine_status,
        machine_unavailable,
        wip_df,
        station,
        current_time,
        solution,
        # 搜索会调用解码器很多次，只保留最终方案的汇总日志。
        verbose=False,
        planning_horizon_end=planning_horizon_end,
    )
    # ------------------ 2. 软约束差异化加权评估（目标函数打分层） ------------------
    # 对解码产出的甘特图进行量化打分（惩罚加权求和，分值越小解越优）：
    # 【处理约束】：
    # 1. 未排任务惩罚（Big-M 极高权重）：每遗留一个批次未排，直接施加天量罚分，驱动算法尽量排满；
    # 2. 交期与优先级延误软约束（次高权重）：延期时长 × 优先级数值，重点压降加急单延误；
    # 3. 换模/换型成本软约束（中等权重）：评估连续生产相同工艺/规格批次的聚合程度；
    # 4. 负载均衡与完工跨度软约束（低权重）：抑制机台忙闲严重不均，提高产线并发效率。
    score, _ = score_schedule(result, current_time)
    return score, result


def _movable_priority_groups(solution, jobs):
    """返回任务数至少为2的同优先级位置组。

    列表中保存的是 ``solution`` 的位置，不是任务下标。这样交换或插入后仍能保持
    不同优先级组之间的相对边界。
    """
    positions_by_priority = {}
    for position, job_index in enumerate(solution):
        priority = jobs.iloc[job_index]['优先级']
        positions_by_priority.setdefault(priority, []).append(position)
    return [
        positions
        for positions in positions_by_priority.values()
        if len(positions) >= 2
    ]


def _neighbor_solution(current_solution, jobs, rng):
    """在随机同优先级组内执行交换或插入，返回新排列。

    返回 ``None`` 表示所有优先级组都只有一个任务，已经没有合法邻域动作。
    """
    candidate = current_solution.copy()
    movable_groups = _movable_priority_groups(candidate, jobs)
    if not movable_groups:
        return None

    positions = rng.choice(movable_groups)
    first, second = rng.sample(positions, 2)

    if rng.random() < SWAP_PROBABILITY:
        candidate[first], candidate[second] = candidate[second], candidate[first]
    else:
        value = candidate.pop(first)
        if first < second:
            second -= 1
        candidate.insert(second, value)

    return candidate


def _should_accept(delta, temperature, rng):
    """更优解必接受；更差解按 ``exp(-delta / temperature)`` 概率接受。"""
    return delta <= 0 or rng.random() < np.exp(-delta / temperature)


def _sa_information(
    best_result,
    best_score,
    initial_score,
    current_time,
    random_seed,
    max_iterations,
    iteration_count,
    no_improve_count,
    initial_temperature,
    cooling_rate,
    early_stop_iterations,
    max_seconds,
    final_temperature,
    stop_reason,
    runtime,
):
    """整理搜索参数、停止原因和分数分项，便于复现实验。"""
    _, score_components = score_schedule(best_result, current_time)
    return {
        'best_score': round(best_score, 2),
        'initial_score': round(initial_score, 2),
        'score_components': score_components,
        'random_seed': random_seed,
        'max_iterations': max_iterations,
        'iterations': iteration_count,
        '无改善迭代次数': no_improve_count,
        'initial_temperature': initial_temperature,
        'cooling_rate': cooling_rate,
        'early_stop_iterations': early_stop_iterations,
        'max_seconds': max_seconds,
        '最终温度': round(final_temperature, 4),
        '停止原因': stop_reason,
        '运行时间(秒)': round(runtime, 2),
    }


def schedule_station(
    pending_df,
    route_equipment_map,
    station_equipment_map,
    machine_uph,
    machine_status,
    machine_unavailable,
    wip_df,
    station,
    current_time,
    initial_temperature=1000,
    cooling_rate=0.95,
    min_temperature=1,
    iterations_per_temp=30,
    early_stop_iterations=500,
    max_seconds=5,
    random_seed=42,
    max_iterations=None,
    planning_horizon_end=None,
):
    """搜索当前工站的任务顺序，返回目标函数最优的已解码方案。

    搜索可以由时间上限、迭代上限、连续无改善次数或温度下限终止。使用固定迭代上限
    且关闭时间上限时，同一输入和随机种子可以得到稳定结果。
    """
    # balanced 是在相同硬约束和优先级边界下，通过模拟退火反复调整任务顺序，
    # 寻找更少未排、更短完工跨度、等待更少且设备负荷更均衡的方案。

    # ------------------ 1. 参数防御与可复现性约束 ------------------
    # 锁定随机种子确保同输入排产结果 100% 幂等可复现，并对降温率/迭代参数做边界校验
    _validate_parameters(
        cooling_rate,
        min_temperature,
        iterations_per_temp,
        max_seconds,
        max_iterations,
    )
    rng = random.Random(random_seed)
    start_clock = time.monotonic()
    snapshot = pd.Timestamp(current_time)

    # ------------------ 2. 工站任务流与物理资源准入约束 ------------------
    # 过滤出当前工站的待排池；如果该工站没有任何可用/正产能机台，直接退化解码生成未排记录与原因
    jobs = pending_df[pending_df['下一工站'] == station].copy().reset_index(drop=True)
    if jobs.empty:
        print(f'{station} 没有待排 Job')
        return None

    machines = [
        machine
        for machine in station_equipment_map.get(station, [])
        if machine in machine_uph and machine_uph[machine] > 0
    ]
    if not machines:
        # 即使没有有效设备，也交给解码器生成完整的未排任务和原因。
        return decode_schedule(
            pending_df,
            route_equipment_map,
            station_equipment_map,
            machine_uph,
            machine_status,
            machine_unavailable,
            wip_df,
            station,
            snapshot,
            list(range(len(jobs))),
            planning_horizon_end=planning_horizon_end,
        )

    # ------------------ 3. 基于贪心启发式生成初始解（基准序列） ------------------
    # 以交期、优先级和设备匹配能力构建初始工单顺序，作为退火搜索的起点
    current_solution = initial_job_order(
        jobs,
        route_equipment_map,
        machines,
        machine_uph,
        machine_status,
        station,
    )

    # ------------------ 4. 目标函数评估器（带完整排产约束的硬解码） ------------------
    # 序列转实际排产：受制于在制锁定、设备维修、产品物理尺寸限制、共享日历约束，并综合违规与延期打分
    def evaluate(solution):
        return _decode_and_score(
            solution,
            pending_df,
            route_equipment_map,
            station_equipment_map,
            machine_uph,
            machine_status,
            machine_unavailable,
            wip_df,
            station,
            snapshot,
            planning_horizon_end,
        )

    current_score, current_result = evaluate(current_solution)
    initial_score = current_score
    best_solution = current_solution.copy()
    best_score = current_score
    best_result = current_result

    temperature = initial_temperature
    iteration_count = 0
    no_improve_count = 0
    stop_reason = '温度达到下限'
    should_stop = False

    # ------------------ 5. 局部搜索与业务优先级硬约束保护 ------------------
    # 扰动只允许在“相同优先级”的工单间交换，绝不允许打乱跨优先级的绝对先后次序
    while temperature > min_temperature and not should_stop:
        for _ in range(iterations_per_temp):
            # 时间硬上限（防求解超时超时中断）与最大步数上限
            if max_iterations is not None and iteration_count >= max_iterations:
                stop_reason = f'达到迭代限制 {max_iterations} 次'
                should_stop = True
                break
            if max_seconds is not None and time.monotonic() - start_clock >= max_seconds:
                stop_reason = f'达到时间限制 {max_seconds} 秒'
                should_stop = True
                break

            candidate_solution = _neighbor_solution(current_solution, jobs, rng)
            if candidate_solution is None:
                stop_reason = '没有可调整的同优先级Job'
                should_stop = True
                break

            candidate_score, candidate_result = evaluate(candidate_solution)
            delta = candidate_score - current_score
            # Metropolis 接受准则：更优则必选，变差则以概率 exp(-delta/T) 接受，用于跳出局部最优
            if _should_accept(delta, temperature, rng):
                current_solution = candidate_solution
                current_score = candidate_score
                current_result = candidate_result

            # ------------------ 6. 最优解跟踪与早停约束 ------------------
            # 若连续数百次迭代目标函数无显著收益（提前收敛），主动熔断退出
            if current_score < best_score - SCORE_IMPROVEMENT_EPSILON:
                best_solution = current_solution.copy()
                best_score = current_score
                best_result = current_result
                no_improve_count = 0
            else:
                no_improve_count += 1

            iteration_count += 1
            if no_improve_count >= early_stop_iterations:
                stop_reason = f'连续 {early_stop_iterations} 次迭代最优解未改善'
                should_stop = True
                break

        temperature *= cooling_rate

    # ------------------ 7. 组装终态元数据并返回 ------------------
    # 封存算法收敛轨迹、得分指标与最终甘特图任务字典
    runtime = time.monotonic() - start_clock
    best_result['sa_info'] = _sa_information(
        best_result,
        best_score,
        initial_score,
        snapshot,
        random_seed,
        max_iterations,
        iteration_count,
        no_improve_count,
        initial_temperature,
        cooling_rate,
        early_stop_iterations,
        max_seconds,
        temperature,
        stop_reason,
        runtime,
    )
    best_result['job_order'] = best_solution

    print(f'SA Best Score: {best_score:.2f}')
    print(f'SA迭代次数: {iteration_count}')
    print(f'SA停止原因: {stop_reason}')
    print(f'SA运行时间: {runtime:.2f} 秒')
    return best_result
