"""可在算法目录直接运行的多工站实验入口。

产品运行和可复现命令行应优先使用 ``product_runner.py``。本文件保留原来的本地实验
用途：选择快速或 SA 策略，逐工站运行，输出单工站文件、评价指标和汇总工作簿。

注意：这个历史实验入口仍按工站独立计算，不把前一工站的新任务占用传给后一工站，
因此不应用作共享设备的正式全工站生产方案。
"""

import os
import sys
import time

import pandas as pd

from data_loader import load_data
from metrics import evaluate_schedule
from output import export_schedule, plot_gantt
from scheduler_heuristic import schedule_station as heuristic_schedule
from scheduler_sa import schedule_station as sa_schedule


DEFAULT_EXCEL_PATH = 'RTD_Dataset_v6.xlsx'
DEFAULT_CURRENT_TIME = '2026-08-12 10:00:00'
DEFAULT_ALGORITHM = 'SA'
DEFAULT_OUTPUT_DIRECTORY = 'schedule_results'

ALGORITHMS = {
    'Priority_LFF_SPT': heuristic_schedule,
    'SA': sa_schedule,
}


class Tee:
    """把标准输出同时写到终端和日志文件。"""

    def __init__(self, *files):
        self.files = files

    def write(self, content):
        for file in self.files:
            file.write(content)
            file.flush()

    def flush(self):
        for file in self.files:
            file.flush()


def _safe_station_filename(station):
    """替换路径分隔符，避免工站名称意外创建子目录。"""
    return str(station).replace('/', '_').replace('\\', '_')


def _result_collections():
    """创建逐工站结果容器；使用命名键比多个平行变量更容易核对。"""
    return {
        'schedules': [],
        'metrics': [],
        'machine_metrics': [],
        'unscheduled': [],
        'unscheduled_reasons': [],
    }


def _print_station_summary(result, runtime):
    """输出当前工站的数量、耗时以及可选 SA 搜索信息。"""
    print(f'工站设备数: {len(result["machines"])}')
    print(f'已排Job数: {len(result["schedule"])}')
    print(f'未排Job数: {len(result["unscheduled_jobs"])}')
    print(f'算法运行时间(秒): {runtime:.2f}')

    if 'sa_info' in result:
        print('\nSA信息:')
        for name, value in result['sa_info'].items():
            print(f'{name}: {value}')

    reasons = result.get('unscheduled_reasons', pd.DataFrame())
    if not reasons.empty:
        print('\n未排原因:')
        for _, row in reasons.iterrows():
            print(f'{row["job_id"]}: {row["未排原因"]}')


def _evaluate_station(result, algorithm_name, station, current_time, runtime):
    """计算单工站指标，并补充算法、工站和运行时间字段。"""
    metrics, machine_metrics = evaluate_schedule(result, current_time)
    metrics.insert(0, '算法', algorithm_name)
    metrics.insert(1, '工站', station)
    metrics['算法运行时间(秒)'] = round(runtime, 2)

    if not machine_metrics.empty:
        machine_metrics.insert(0, '算法', algorithm_name)
        machine_metrics.insert(1, '工站', station)

    print('\n排产评价指标:')
    for name, value in metrics.iloc[0].items():
        if name not in {'算法', '工站'}:
            print(f'{name}: {value}')

    return metrics, machine_metrics


def _export_station(result, station, current_time, algorithm_directory):
    """输出当前工站的 Excel 和甘特图。"""
    safe_station = _safe_station_filename(station)
    export_schedule(
        result,
        station,
        output_path=os.path.join(
            algorithm_directory,
            f'{safe_station}_排产方案.xlsx',
        ),
    )
    plot_gantt(
        result,
        current_time,
        save_path=os.path.join(
            algorithm_directory,
            f'{safe_station}_甘特图.png',
        ),
        show=False,
    )


def _append_station_results(collections, result, station, metrics, machine_metrics):
    """把非空单工站结果加入最终汇总容器。"""
    schedule = result['schedule']
    if not schedule.empty:
        schedule = schedule.copy()
        schedule.insert(0, '排产工站', station)
        collections['schedules'].append(schedule)

    collections['metrics'].append(metrics)
    if not machine_metrics.empty:
        collections['machine_metrics'].append(machine_metrics)

    unscheduled = result['unscheduled_jobs']
    if not unscheduled.empty:
        unscheduled = unscheduled.copy()
        unscheduled.insert(0, '排产工站', station)
        collections['unscheduled'].append(unscheduled)

    reasons = result.get('unscheduled_reasons', pd.DataFrame())
    if not reasons.empty:
        reasons = reasons.copy()
        reasons.insert(0, '排产工站', station)
        collections['unscheduled_reasons'].append(reasons)


def _combine(frames, sort=False):
    """合并逐工站 DataFrame；没有记录时返回空表。"""
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True, sort=sort)


def _combined_results(collections):
    """生成最终五张汇总表，并统一排程时间文本格式。"""
    combined = {
        'schedule': _combine(collections['schedules']),
        # 原脚本对指标使用 sort=False，保留列出现顺序。
        'metrics': _combine(collections['metrics'], sort=False),
        'machine_metrics': _combine(collections['machine_metrics']),
        'unscheduled': _combine(collections['unscheduled']),
        'unscheduled_reasons': _combine(collections['unscheduled_reasons']),
    }

    if not combined['schedule'].empty:
        for column in ('开始时间', '完成时间'):
            if column in combined['schedule'].columns:
                combined['schedule'][column] = pd.to_datetime(
                    combined['schedule'][column]
                ).dt.strftime('%Y-%m-%d %H:%M:%S')
    return combined


def _write_experiment_summary(combined, algorithm_directory):
    """保存评价指标 CSV 和跨工站汇总工作簿，返回两个路径。"""
    metrics_path = os.path.join(algorithm_directory, '评价指标.csv')
    combined['metrics'].to_csv(metrics_path, index=False, encoding='utf-8-sig')

    summary_path = os.path.join(algorithm_directory, '全部工站排产汇总.xlsx')
    with pd.ExcelWriter(summary_path, engine='openpyxl') as writer:
        combined['schedule'].to_excel(writer, sheet_name='全部排产', index=False)
        combined['metrics'].to_excel(writer, sheet_name='评价指标', index=False)
        combined['machine_metrics'].to_excel(
            writer, sheet_name='设备指标', index=False
        )
        combined['unscheduled'].to_excel(
            writer, sheet_name='未排产任务', index=False
        )
        combined['unscheduled_reasons'].to_excel(
            writer, sheet_name='未排原因', index=False
        )
    return metrics_path, summary_path


def _execute_experiment(
    excel_path,
    current_time,
    algorithm_name,
    algorithm_directory,
):
    """执行逐工站实验；调用方负责日志重定向。"""
    if algorithm_name not in ALGORITHMS:
        raise ValueError(f'未知算法: {algorithm_name}')
    schedule_function = ALGORITHMS[algorithm_name]

    print('=' * 60)
    print(f'算法: {algorithm_name}')
    print(f'排产时间: {current_time}')
    print('=' * 60)

    (
        pending_df,
        route_equipment_map,
        station_equipment_map,
        machine_uph,
        machine_status,
        machine_unavailable,
        wip_df,
    ) = load_data(excel_path)
    stations = sorted(pending_df['下一工站'].dropna().unique().tolist())

    print(f'待排工站数: {len(stations)}')
    print(f'待排Job数: {len(pending_df)}')
    print(f'设备数: {len(machine_uph)}')

    collections = _result_collections()
    for station in stations:
        print('\n' + '=' * 60)
        print(f'开始排产工站: {station}')
        print('=' * 60)

        started = time.monotonic()
        result = schedule_function(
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
        runtime = time.monotonic() - started
        if result is None:
            continue

        _print_station_summary(result, runtime)
        metrics, machine_metrics = _evaluate_station(
            result,
            algorithm_name,
            station,
            current_time,
            runtime,
        )
        _export_station(result, station, current_time, algorithm_directory)
        _append_station_results(
            collections,
            result,
            station,
            metrics,
            machine_metrics,
        )

    combined = _combined_results(collections)
    metrics_path, summary_path = _write_experiment_summary(
        combined, algorithm_directory
    )

    print('\n' + '=' * 60)
    print('全部工站排产完成')
    print('=' * 60)
    print(f'算法: {algorithm_name}')
    print(f'总已排Job数: {len(combined["schedule"])}')
    print(f'总未排Job数: {len(combined["unscheduled"])}')
    total_runtime = (
        combined['metrics']['算法运行时间(秒)'].sum()
        if not combined['metrics'].empty
        else 0
    )
    print(f'总算法运行时间(秒): {total_runtime:.2f}')
    print(f'评价指标: {metrics_path}')
    print(f'汇总文件: {summary_path}')
    print('=' * 60)


def run_experiment(
    excel_path=DEFAULT_EXCEL_PATH,
    current_time=DEFAULT_CURRENT_TIME,
    algorithm_name=DEFAULT_ALGORITHM,
    output_directory=DEFAULT_OUTPUT_DIRECTORY,
):
    """运行本地实验并同时保存终端日志。

    参数默认值保持原脚本行为。将执行逻辑放入函数后，导入 ``main`` 不再自动启动
    长时间排产，也方便调试器从本函数进入。
    """
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

    algorithm_directory = os.path.join(output_directory, algorithm_name)
    os.makedirs(algorithm_directory, exist_ok=True)
    log_path = os.path.join(algorithm_directory, '运行日志.txt')

    console = sys.stdout
    with open(log_path, 'w', encoding='utf-8-sig') as log_file:
        sys.stdout = Tee(console, log_file)
        try:
            _execute_experiment(
                excel_path,
                current_time,
                algorithm_name,
                algorithm_directory,
            )
            print(f'运行日志: {log_path}')
        finally:
            # 即使排产或导出报错，也必须恢复调用进程的标准输出。
            sys.stdout = console


def main():
    """使用文件顶部默认参数运行历史实验。"""
    run_experiment()


if __name__ == '__main__':
    main()
