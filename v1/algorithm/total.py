"""历史单文件示例的兼容入口。

旧版 ``total.py`` 把数据读取、派工、绘图和 Excel 导出复制在一个824行文件中，并且
依赖当前数据集已经不存在的“工站-设备表”。现在核心实现已经分别位于：

- ``product_data.py`` / ``data_loader.py``：数据处理；
- ``scheduler_heuristic.py`` / ``decoder.py``：快速排产；
- ``output.py``：甘特图和 Excel；
- ``main.py``：多工站实验入口。

本文件只保留旧示例常用的函数名，避免继续维护第二套实现。新代码不要从这里导入。
"""

from data_loader import load_data as _load_current_data
from main import run_experiment
from output import export_schedule, plot_gantt
from scheduler_heuristic import schedule_station as _schedule_current_station


def load_data(excel_path):
    """按旧 ``total.py`` 接口返回五项数据，不包含状态和维修字典。"""
    (
        pending_df,
        route_equipment_map,
        station_equipment_map,
        machine_uph,
        _machine_status,
        _machine_unavailable,
        wip_df,
    ) = _load_current_data(excel_path)
    return (
        pending_df,
        route_equipment_map,
        station_equipment_map,
        machine_uph,
        wip_df,
    )


def schedule_station(
    pending_df,
    route_equipment_map,
    station_equipment_map,
    machine_uph,
    wip_df,
    station,
    current_time,
):
    """适配旧七参数签名，并按旧逻辑把所有已登记设备视为可用。"""
    machine_status = {machine: '空闲' for machine in machine_uph}
    machine_unavailable = {machine: [] for machine in machine_uph}
    return _schedule_current_station(
        pending_df,
        route_equipment_map,
        station_equipment_map,
        machine_uph,
        machine_status,
        machine_unavailable,
        wip_df,
        station,
        current_time,
    )


def main():
    """运行当前可维护的多工站实验流程。"""
    run_experiment()


if __name__ == '__main__':
    main()
