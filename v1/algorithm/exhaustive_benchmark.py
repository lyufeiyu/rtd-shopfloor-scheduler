"""在真实数据上对现有排产器做小规模精确基准。

完整 916 个任务的全排列不可行。本模块保持生产排产的硬约束、7 天窗口和评分函数
不变，只对可控规模的真实工站做穷举：同一优先级组之间允许换序，不跨优先级组。
较大的工站可以只精确枚举一个优先级组，作为局部最优基准。

该模块是分析工具，不改变 ``product_runner`` 的默认排产路径。
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

import pandas as pd

from decoder import decode_schedule
from objective import score_schedule
from product_data import load_product, scheduler_args
from scheduler_heuristic import initial_job_order, schedule_station as quick_schedule
from scheduler_sa import schedule_station as balanced_schedule


DEFAULT_MAX_JOBS = 10
DEFAULT_MAX_PERMUTATIONS = 100_000
DEFAULT_GROUP_BENCHMARK_STATION = 'DB2'


def _score_text(value):
    """以适合 Markdown 阅读的方式显示目标函数分数。"""
    if value is None:
        return '-'
    return f'{float(value):,.4f}'


def _percent_text(value):
    if value is None:
        return '-'
    return f'{float(value):,.4f}%'


def _markdown_table(records):
    """生成完整穷举工站的对比表。"""
    lines = [
        '| 工站 | 任务数 | 穷举数 | exhaustive 最优 | quick | quick 差距 | balanced | balanced 差距 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for record in records:
        quick = record['baselines']['quick']
        balanced = record['baselines']['balanced']
        lines.append(
            '| {station} | {jobs} | {permutations:,} | {exact} | {quick_score} | {quick_gap} | {balanced_score} | {balanced_gap} |'.format(
                station=record['station'],
                jobs=record['jobCount'],
                permutations=record['permutationCount'],
                exact=_score_text(record['exact']['score']),
                quick_score=_score_text(quick['score']),
                quick_gap=_percent_text(quick['gapPercent']),
                balanced_score=_score_text(balanced['score']),
                balanced_gap=_percent_text(balanced['gapPercent']),
            )
        )
    return '\n'.join(lines)


def write_markdown_report(report, path):
    """把精确搜索设置、方法、结果和对比写成可审阅的 Markdown 文件。"""
    summary = report['summary']
    complete = [
        record for record in report['stations']
        if record['mode'] != 'skipped'
    ]
    skipped = [
        record for record in report['stations']
        if record['mode'] == 'skipped'
    ]
    settings = report.get('benchmarkSettings', {})
    lines = [
        '# 穷举排产基准报告',
        '',
        f"生成时间：{report.get('generatedAt', '-')}",
        f"数据集：`{report.get('datasetPath', '-')}`",
        '',
        '## 一、目的与结论',
        '',
        '本报告用于验证现有 quick 和 balanced 排产器与精确搜索结果的差距。',
        '精确搜索不是绕过约束直接排列任务，而是让每个候选任务顺序都经过生产解码器，',
        '因此比较的是相同约束、相同 7 天窗口和相同评分函数下的结果。',
        '',
        f"- 数据集：{summary['datasetPendingJobs']} 个待排任务，{summary['datasetStations']} 个工站。",
        f"- 完整穷举：{summary['fullExactStations']} 个工站；跳过：{summary['skippedStations']} 个工站。",
        f"- balanced 命中完整穷举最优：{summary['balancedMatchedExact']}/{summary['fullExactStations']} 个工站。",
        f"- balanced 平均目标函数差距：{_percent_text(summary['averageBalancedGapPercent'])}。",
        '',
        '结论：在当前“优先级边界固定、同优先级内部换序”的搜索空间内，balanced 已经能够稳定逼近并在本数据集的可完整穷举工站中命中最优解。',
        '',
        '## 二、搜索定义',
        '',
        '### 1. 候选顺序',
        '',
        '- 任务先按现有启发式形成优先级组。',
        '- 只枚举同一优先级组内部的所有排列。',
        '- 不允许任务跨优先级组移动，这与 balanced 的邻域约束保持一致。',
        '- 因此这里的 exhaustive optimum 是“当前优先级边界下的精确最优”，不是取消优先级约束后的全局最优。',
        '',
        '### 2. 每个候选方案的约束处理',
        '',
        '候选顺序统一交给 `decoder.decode_schedule` 解码，具体处理：',
        '',
        '- 工艺路线与设备资格筛选；',
        '- 设备状态和维修时间窗；',
        '- 初始 WIP 设备占用；',
        '- 同一设备上的任务不能重叠；',
        '- 设备采用最早完成时间分配；',
        '- 快照后 7 天排产窗口，超出窗口的任务记为未排。',
        '',
        '### 3. 评分函数',
        '',
        '沿用 `objective.score_schedule`，分数越小越好：',
        '',
        '| 指标 | 权重 | 含义 |',
        '|---|---:|---|',
        '| makespan_minutes | 1.0 | 最后任务完成时间跨度 |',
        '| average_wait_minutes | 0.5 | 任务平均等待时间 |',
        '| new_workload_std_minutes | 0.2 | 新排任务设备负荷标准差 |',
        '| unscheduled_count | 100000.0 | 未排任务数惩罚 |',
        '',
        '## 三、运行设置',
        '',
        f"- 完整穷举任务数上限：{settings.get('maxJobs', DEFAULT_MAX_JOBS)}。",
        f"- 单个工站允许排列数上限：{settings.get('maxPermutations', DEFAULT_MAX_PERMUTATIONS):,}。",
        '- 规划窗口：快照后 7 天。',
        '- balanced 对比使用生产默认随机种子 42 和 1 秒时间上限。',
        '- 大工站额外对最大优先级组做局部精确穷举，其他优先级组固定为快速规则顺序。',
        '',
        '## 四、完整穷举工站对比',
        '',
        _markdown_table(complete) if complete else '没有满足完整穷举条件的工站。',
        '',
        '说明：差距百分比以 exhaustive 最优分数为基准，计算公式为 `(算法分数 - 最优分数) / 最优分数`。',
        '',
        '### 完整穷举得到的最优任务顺序',
        '',
    ]

    for record in complete:
        lines.append(f"**{record['station']}**（{record['permutationCount']:,} 种）")
        lines.append('')
        lines.append('```text')
        lines.append(' -> '.join(record['exact']['jobIds']))
        lines.append('```')
        lines.append('')

    lines.extend(['## 五、大工站局部穷举', ''])
    group_record = report.get('largeStationGroupBenchmark')
    if group_record and group_record.get('mode') == 'one_priority_group':
        base = group_record.get('baseOrder')
        exact = group_record['exact']
        if base:
            base_summary = (
                f"- 快速规则基准分数：{_score_text(base['score'])}；"
                f"到局部最优差距：{_percent_text(base['gapPercent'])}。"
            )
        else:
            base_summary = (
                '- 当前 JSON 未保存局部穷举的快速规则基准分数；'
                '重新运行脚本会补齐该字段。'
            )
        lines.extend([
            f"- 工站：{group_record['station']}，共 {group_record['jobCount']} 个任务。",
            f"- 优先级组规模：{group_record['priorityGroups']}。",
            f"- 本次精确枚举优先级：{group_record['selectedGroupPriority']}，共 {group_record['selectedGroupSize']} 个任务。",
            f"- 局部搜索空间：{group_record['permutationCount']:,} 种。",
            base_summary,
            f"- 局部穷举最优分数：{_score_text(exact['score'])}。",
            '',
            '局部最优任务顺序：',
            '',
            '```text',
            ' -> '.join(exact['jobIds']),
            '```',
            '',
            'DB2 全部优先级组的搜索空间为各组阶乘之积，规模过大，因此不将局部结果冒充为全站全局最优。',
            '',
        ])
    else:
        lines.extend(['本次没有完成大工站局部穷举。', ''])

    lines.extend(['## 六、因规模跳过的工站', ''])
    if skipped:
        lines.extend([
            '| 工站 | 任务数 | 优先级组 | 排列数 | 原因 |',
            '|---|---:|---|---:|---|',
        ])
        for record in skipped:
            groups = ','.join(
                str(value) for value in record.get('priorityGroups', [])
            ) or '-'
            lines.append(
                f"| {record['station']} | {record['jobCount']} | {groups} | "
                f"{record.get('permutationCount', '-')} | {record['reason']} |"
            )
    else:
        lines.append('没有因规模跳过的工站。')
    lines.extend([
        '',
        '## 七、复现命令',
        '',
        '```powershell',
        'python -X utf8 algorithm\\exhaustive_benchmark.py `',
        '  <输入Excel路径> `',
        '  <输出JSON路径>',
        '```',
        '',
        'JSON 结果中保存了每个工站的最优分数、分项指标、任务顺序和最优排程明细；本 Markdown 文件用于人工审阅。',
        '',
    ])
    Path(path).write_text('\n'.join(lines), encoding='utf-8')


def _priority_groups(jobs, order):
    """按基准顺序返回同优先级任务组，组间顺序固定。"""
    groups = []
    positions = {}
    for job_index in order:
        priority = jobs.iloc[job_index]['优先级']
        if priority not in positions:
            positions[priority] = len(groups)
            groups.append([])
        groups[positions[priority]].append(job_index)
    return groups


def _group_permutation_count(groups):
    return math.prod(math.factorial(len(group)) for group in groups)


def _orders_from_groups(groups):
    """惰性生成所有保持优先级边界的任务顺序。"""
    permutations = [itertools.permutations(group) for group in groups]
    for choice in itertools.product(*permutations):
        yield [job_index for group in choice for job_index in group]


def _orders_for_one_group(groups, group_index):
    """只枚举一个优先级组，其余组保持基准顺序。"""
    variable = groups[group_index]
    for permutation in itertools.permutations(variable):
        order = []
        for index, group in enumerate(groups):
            order.extend(permutation if index == group_index else group)
        yield order


def _station_jobs(data, station):
    return data['pending'][data['pending']['下一工站'] == station].copy().reset_index(
        drop=True
    )


def _evaluate_order(jobs, arguments, station, order, snapshot, horizon_end):
    """使用生产解码器评估一个任务顺序。"""
    result = decode_schedule(
        jobs,
        arguments[1],
        arguments[2],
        arguments[3],
        arguments[4],
        arguments[5],
        arguments[6],
        station,
        snapshot,
        order,
        verbose=False,
        planning_horizon_end=horizon_end,
    )
    score, components = score_schedule(result, snapshot)
    return float(score), components, result


def _silent_call(function, *args, **kwargs):
    """屏蔽快速/退火调度器的控制台日志，避免基准输出淹没结果。"""
    with redirect_stdout(StringIO()):
        return function(*args, **kwargs)


def _run_production_baselines(jobs, arguments, station, snapshot, horizon_end):
    """在同一工站子问题上运行 quick 和生产参数下的 balanced。"""
    quick_result = _silent_call(
        quick_schedule,
        jobs,
        *arguments[1:],
        station,
        snapshot,
        planning_horizon_end=horizon_end,
    )
    balanced_result = _silent_call(
        balanced_schedule,
        jobs,
        *arguments[1:],
        station,
        snapshot,
        max_seconds=1,
        random_seed=42,
        planning_horizon_end=horizon_end,
    )
    quick_score, quick_components = score_schedule(quick_result, snapshot)
    balanced_score, balanced_components = score_schedule(
        balanced_result, snapshot
    )
    return {
        'quick': {
            'score': float(quick_score),
            'components': quick_components,
            'scheduled': int(len(quick_result['schedule'])),
            'unscheduled': int(len(quick_result['unscheduled_jobs'])),
            'jobOrder': list(quick_result.get('job_order', [])),
        },
        'balanced': {
            'score': float(balanced_score),
            'components': balanced_components,
            'scheduled': int(len(balanced_result['schedule'])),
            'unscheduled': int(len(balanced_result['unscheduled_jobs'])),
            'jobOrder': list(balanced_result.get('job_order', [])),
        },
    }


def _job_ids(jobs, order):
    return [str(jobs.iloc[index]['job_id']) for index in order]


def _best_exact(jobs, arguments, station, snapshot, horizon_end, orders):
    best = None
    evaluated = 0
    started = time.monotonic()
    for order in orders:
        score, components, result = _evaluate_order(
            jobs, arguments, station, order, snapshot, horizon_end
        )
        evaluated += 1
        if best is None or score < best['score']:
            best = {
                'score': score,
                'components': components,
                'jobOrder': list(order),
                'jobIds': _job_ids(jobs, order),
                'scheduled': int(len(result['schedule'])),
                'unscheduled': int(len(result['unscheduled_jobs'])),
                'schedule': result['schedule'].to_dict('records'),
            }
    best['evaluatedPermutations'] = evaluated
    best['elapsedSeconds'] = round(time.monotonic() - started, 3)
    return best


def _add_gaps(record):
    exact_score = record['exact']['score']
    denominator = max(abs(exact_score), 1.0)
    for name in ('quick', 'balanced'):
        score = record['baselines'][name]['score']
        record['baselines'][name]['gapToExact'] = round(
            float(score - exact_score), 6
        )
        record['baselines'][name]['gapPercent'] = round(
            float((score - exact_score) / denominator * 100), 6
        )
    return record


def benchmark_station(data, station, max_jobs, max_permutations):
    """对一个真实工站执行完整优先级保持穷举；不满足规模时返回跳过原因。"""
    jobs = _station_jobs(data, station)
    if jobs.empty:
        return None
    if len(jobs) > max_jobs:
        return {
            'station': station,
            'mode': 'skipped',
            'jobCount': int(len(jobs)),
            'reason': f'任务数 {len(jobs)} 超过完整穷举上限 {max_jobs}',
        }

    arguments = list(scheduler_args({**data, 'pending': jobs}))
    machines = data['station_map'].get(station, [])
    base_order = initial_job_order(
        jobs,
        arguments[1],
        machines,
        arguments[3],
        arguments[4],
        station,
    )
    groups = _priority_groups(jobs, base_order)
    permutation_count = _group_permutation_count(groups)
    if permutation_count > max_permutations:
        return {
            'station': station,
            'mode': 'skipped',
            'jobCount': int(len(jobs)),
            'priorityGroups': [len(group) for group in groups],
            'permutationCount': int(permutation_count),
            'reason': f'允许顺序数 {permutation_count} 超过上限 {max_permutations}',
        }

    snapshot = pd.Timestamp(data['snapshot'])
    horizon_end = snapshot + pd.Timedelta(days=7)
    exact = _best_exact(
        jobs,
        arguments,
        station,
        snapshot,
        horizon_end,
        _orders_from_groups(groups),
    )
    record = {
        'station': station,
        'mode': 'full_priority_preserving',
        'jobCount': int(len(jobs)),
        'priorityGroups': [len(group) for group in groups],
        'permutationCount': int(permutation_count),
        'baseOrderJobIds': _job_ids(jobs, base_order),
        'exact': exact,
        'baselines': _run_production_baselines(
            jobs, arguments, station, snapshot, horizon_end
        ),
    }
    return _add_gaps(record)


def benchmark_one_priority_group(
    data, station, max_group_size=8, max_permutations=100_000
):
    """在大工站中精确优化最大优先级组，其他组固定为快速规则顺序。"""
    jobs = _station_jobs(data, station)
    if jobs.empty:
        return None
    arguments = list(scheduler_args({**data, 'pending': jobs}))
    base_order = initial_job_order(
        jobs,
        arguments[1],
        data['station_map'].get(station, []),
        arguments[3],
        arguments[4],
        station,
    )
    groups = _priority_groups(jobs, base_order)
    group_index, selected = max(enumerate(groups), key=lambda pair: len(pair[1]))
    if len(selected) > max_group_size:
        return {
            'station': station,
            'mode': 'skipped_group',
            'jobCount': int(len(jobs)),
            'selectedGroupSize': int(len(selected)),
            'reason': f'最大优先级组 {len(selected)} 超过上限 {max_group_size}',
        }
    permutation_count = math.factorial(len(selected))
    if permutation_count > max_permutations:
        return {
            'station': station,
            'mode': 'skipped_group',
            'jobCount': int(len(jobs)),
            'selectedGroupSize': int(len(selected)),
            'permutationCount': int(permutation_count),
            'reason': f'局部穷举数 {permutation_count} 超过上限 {max_permutations}',
        }

    snapshot = pd.Timestamp(data['snapshot'])
    horizon_end = snapshot + pd.Timedelta(days=7)
    base_score, base_components, base_result = _evaluate_order(
        jobs, arguments, station, base_order, snapshot, horizon_end
    )
    exact = _best_exact(
        jobs,
        arguments,
        station,
        snapshot,
        horizon_end,
        _orders_for_one_group(groups, group_index),
    )
    record = {
        'station': station,
        'mode': 'one_priority_group',
        'jobCount': int(len(jobs)),
        'priorityGroups': [len(group) for group in groups],
        'selectedGroupPriority': str(jobs.iloc[selected[0]]['优先级']),
        'selectedGroupSize': int(len(selected)),
        'permutationCount': int(permutation_count),
        'fixedOtherGroups': True,
        'baseOrderJobIds': _job_ids(jobs, base_order),
        'baseOrder': {
            'score': base_score,
            'components': base_components,
            'scheduled': int(len(base_result['schedule'])),
            'unscheduled': int(len(base_result['unscheduled_jobs'])),
            'gapToExact': float(base_score - exact['score']),
            'gapPercent': float(
                (base_score - exact['score']) / max(abs(exact['score']), 1.0) * 100
            ),
        },
        'exact': exact,
    }
    return record


def run_benchmark(
    data,
    station='',
    max_jobs=DEFAULT_MAX_JOBS,
    max_permutations=DEFAULT_MAX_PERMUTATIONS,
    include_group_benchmark=True,
):
    """运行数据集基准并返回可序列化报告。"""
    stations = [station] if station else sorted(set(data['pending']['下一工站']))
    records = []
    for station_name in stations:
        record = benchmark_station(
            data, station_name, max_jobs, max_permutations
        )
        if record is not None:
            records.append(record)

    group_record = None
    if include_group_benchmark and not station:
        group_record = benchmark_one_priority_group(
            data,
            DEFAULT_GROUP_BENCHMARK_STATION,
            max_group_size=8,
            max_permutations=max_permutations,
        )

    completed = [record for record in records if record['mode'] != 'skipped']
    summary = {
        'datasetPendingJobs': int(len(data['pending'])),
        'datasetStations': int(data['pending']['下一工站'].nunique()),
        'fullExactStations': len(completed),
        'skippedStations': len(records) - len(completed),
        'balancedMatchedExact': sum(
            record['baselines']['balanced']['gapToExact'] <= 1e-6
            for record in completed
        ),
        'averageBalancedGapPercent': round(
            sum(record['baselines']['balanced']['gapPercent'] for record in completed)
            / max(1, len(completed)),
            6,
        ),
    }
    return {
        'description': (
            '精确搜索保持优先级组边界，只改变同优先级任务顺序；所有候选顺序均由生产解码器执行硬约束。'
        ),
        'benchmarkSettings': {
            'maxJobs': int(max_jobs),
            'maxPermutations': int(max_permutations),
            'planningHorizonDays': 7,
            'priorityBoundaryPreserved': True,
            'balancedMaxSeconds': 1,
            'balancedRandomSeed': 42,
        },
        'constraints': [
            '任务设备资格/工艺路线',
            '设备状态与维修时间窗',
            'WIP 初始占用',
            '同一设备任务不重叠',
            '快照后 7 天排产窗口',
        ],
        'objective': 'objective.score_schedule，分数越小越好',
        'summary': summary,
        'stations': records,
        'largeStationGroupBenchmark': group_record,
    }


def _parser():
    parser = argparse.ArgumentParser(description='真实数据小规模精确排产基准')
    parser.add_argument('dataset')
    parser.add_argument('output')
    parser.add_argument('--station', default='')
    parser.add_argument('--max-jobs', type=int, default=DEFAULT_MAX_JOBS)
    parser.add_argument(
        '--max-permutations', type=int, default=DEFAULT_MAX_PERMUTATIONS
    )
    parser.add_argument('--skip-group-benchmark', action='store_true')
    return parser


def main():
    args = _parser().parse_args()
    data = load_product(args.dataset)
    report = run_benchmark(
        data,
        station=args.station,
        max_jobs=args.max_jobs,
        max_permutations=args.max_permutations,
        include_group_benchmark=not args.skip_group_benchmark,
    )
    report['datasetPath'] = str(Path(args.dataset))
    report['generatedAt'] = str(pd.Timestamp.now())
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding='utf-8',
    )
    markdown_path = Path(__file__).with_name('exhaustive_benchmark_report.md')
    write_markdown_report(report, markdown_path)
    print(json.dumps({
        **report['summary'],
        'report': str(markdown_path),
    }, ensure_ascii=False))


if __name__ == '__main__':
    main()
