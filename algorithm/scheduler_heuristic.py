"""快速排产策略：Priority → LFF → SPT，再交给统一解码器。"""

from data_contract import BLOCKED
from decoder import decode_schedule


def initial_job_order(
    jobs,
    route_equipment_map,
    machines,
    machine_uph,
    machine_status,
    station,
):
    """生成稳定的启发式任务顺序。

    排序键依次是：

    1. 优先级降序（Priority，数字越大越紧急）；
    2. 合法候选设备数升序（LFF，越不灵活越先排）；
    3. 最快加工时长升序（SPT）；
    4. 完全相同时保留任务输入顺序。

    这里仅生成顺序。实际设备分配、WIP 和维修避让统一由 ``decode_schedule`` 完成。
    """
    station_machines = set(machines)

    def ranking_key(job_index):
        job = jobs.iloc[job_index]
        configured = job.get(
            '_allowed',
            route_equipment_map.get((job['工艺路线'], station), []),
        )
        valid_machines = [
            machine
            for machine in configured
            if machine in station_machines
            and machine_uph.get(machine, 0) > 0
            and machine_status.get(machine, '未知') not in BLOCKED
        ]
        shortest_duration = min(
            (
                job['数量'] / machine_uph[machine] * 60
                for machine in valid_machines
            ),
            default=float('inf'),
        )
        return -job['优先级'], len(valid_machines), shortest_duration

    return sorted(range(len(jobs)), key=ranking_key)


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
    planning_horizon_end=None,
):
    """使用快速规则生成当前工站任务顺序并完成解码。"""

    # ------------------ 1. 过滤当前工站候选任务池 ------------------
    # 按单工站范围切片提取出待安排的任务
    jobs = pending_df[pending_df['下一工站'] == station].reset_index(drop=True)

    # ------------------ 2. 启发式静态规则定序 ------------------
    # 综合遵循：优先级优先 -> 最早交期（EDD）-> 合法选择设备数量少的任务-> 最短工时（SPT）等制造经验规则一次性出序
    order = initial_job_order(
        jobs,
        route_equipment_map,
        station_equipment_map.get(station, []),
        machine_uph,
        machine_status,
        station,
    )

    # ------------------ 3. 一次性确定性解码（O(N) 贪心装箱） ------------------
    # 严格按照定序结果，逐个任务寻找“最早可用机台”，受制于所有设备/在制/维修日历
    return decode_schedule(
        pending_df,
        route_equipment_map,
        station_equipment_map,
        machine_uph,
        machine_status,
        machine_unavailable,
        wip_df,
        station,
        current_time,
        order,
        planning_horizon_end=planning_horizon_end,
    )
