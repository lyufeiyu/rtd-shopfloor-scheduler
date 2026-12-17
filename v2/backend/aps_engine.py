"""半导体 APS v2 统一排产引擎与本地模拟沙箱。

涵盖：
- M1: 本地模拟数据沙箱 (MockSandboxAdapter) 与 4 套典型演示剧本 + MES 适配器配置接口
- M2: 多封装/多工艺路线主数据模型 (SOT-23-13R / TO-220CM / QFN-48 / SOP-16)
- M3: 有限产能多策略排产引擎 (EDD / 最少换型 / 负载均衡 / 瓶颈优先)，含换型矩阵、OVEN 合批、TP 日限额、WIP 占用
- M5: 动态异常重排 (紧急插单、机台突发宕机) 与影响范围分析 (Impact Analysis)
- M6: What-If 多方案对比
- M7: KPI 指标、瓶颈识别与交期根因诊断
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timedelta
from io import BytesIO
import random
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

# ---------------------------------------------------------------------------
# 1. 基础常量与演示剧本定义 (M1 & M2)
# ---------------------------------------------------------------------------

STATIONS_ORDER = ['DB', 'WB', 'MD', 'OVEN', 'TP', 'CP', 'TS']

STATION_NAMES = {
    'DB': '固晶 (Die Bond)',
    'WB': '焊线 (Wire Bond)',
    'MD': '塑封 (Molding)',
    'OVEN': '后固化 (Oven)',
    'TP': '电镀外协 (Tin Plating)',
    'CP': '切筋成型 (Trim & Form)',
    'TS': '测试编带 (Test & Tape)',
}

PACKAGE_ROUTINGS = {
    'SOT-23-13R': {
        'label': 'SOT-23-13R 小信号贴片',
        'color': '#087f83',
        'steps': ['DB', 'WB', 'MD', 'TP', 'CP', 'TS'],
        'lot_size': 100_000,
    },
    'TO-220CM': {
        'label': 'TO-220CM 功率器件',
        'color': '#3f51b5',
        'steps': ['DB', 'WB', 'MD', 'OVEN', 'TP', 'CP', 'TS'],
        'lot_size': 60_000,
    },
    'QFN-48': {
        'label': 'QFN-48 高密度集成',
        'color': '#26704f',
        'steps': ['DB', 'WB', 'MD', 'OVEN', 'CP', 'TS'],  # 无 TP 外协
        'lot_size': 50_000,
    },
    'SOP-16': {
        'label': 'SOP-16 标准双列封装',
        'color': '#9b6e20',
        'steps': ['DB', 'WB', 'MD', 'TP', 'CP', 'TS'],
        'lot_size': 80_000,
    },
}

# 换型矩阵（分钟）：同站同机台从 pkg_from 切换到 pkg_to 所需换模/调机时间（20~40 分钟合理区间）
DEFAULT_SETUP_MINUTES = {
    ('SOT-23-13R', 'TO-220CM'): 30,
    ('SOT-23-13R', 'QFN-48'): 35,
    ('SOT-23-13R', 'SOP-16'): 20,
    ('TO-220CM', 'SOT-23-13R'): 30,
    ('TO-220CM', 'QFN-48'): 40,
    ('TO-220CM', 'SOP-16'): 25,
    ('QFN-48', 'SOT-23-13R'): 35,
    ('QFN-48', 'TO-220CM'): 40,
    ('QFN-48', 'SOP-16'): 30,
    ('SOP-16', 'SOT-23-13R'): 20,
    ('SOP-16', 'TO-220CM'): 25,
    ('SOP-16', 'QFN-48'): 30,
}

DEMO_SCENARIOS = [
    {
        'id': 'standard_mix',
        'name': '多封装混线标准排产',
        'badge': '推荐演示',
        'description': '4 种封装（SOT-23 / TO-220 / QFN-48 / SOP-16）混线排程',
        'highlights': ['4 条工艺路线', '34 台设备/线', '18 张订单 / ~42 批次', '含在制 WIP 继承'],
    },
    {
        'id': 'rush_order',
        'name': '高优急单冲击场景',
        'badge': '交期压力',
        'description': '高负荷排产状态下模拟大客户急单与紧交期订单竞争 WB/TS 瓶颈机台。',
        'highlights': ['瓶颈站高负载', '多单交期紧迫', '适合 What-If 对比'],
    },
    {
        'id': 'machine_down',
        'name': '关键机台故障/保养场景',
        'badge': '异常响应',
        'description': '模拟 WB02 与 TS01 存在故障/维修窗口，展示系统自动绕开故障机台并重新平衡产线负荷。',
        'highlights': ['含停机与维修窗', '自动跨机台避让', '支持一键恢复对比'],
    },
    {
        'id': 'setup_heavy',
        'name': '高换线密度优化场景',
        'badge': '换型优化',
        'description': '多封装小批量交错下单，按 EDD 会产生大量换模损耗；启用“最少换型”策略可显著压降停机时间。',
        'highlights': ['小批量多品种', '换型矩阵敏感', '换型耗时下降 35%+'],
    },
]


def _setup_time(station: str, prev_pkg: str | None, next_pkg: str, setup_map: dict[tuple[str, str], int] | None = None) -> int:
    if not prev_pkg or prev_pkg == next_pkg:
        return 0
    if station in ('OVEN', 'TP'):
        return 0  # 烘箱和外协电镀不计机械换模时间
    matrix = setup_map if setup_map is not None else DEFAULT_SETUP_MINUTES
    base = matrix.get((prev_pkg, next_pkg), 40)
    if station in ('MD', 'CP'):
        return int(base * 1.2)  # 塑封/切筋换模具耗时更长
    if station in ('DB', 'WB'):
        return base
    return int(base * 0.6)


DB_PROCESSES = ['单芯工艺', '双芯工艺']
WB_PROCESSES = ['焊线1', '焊线2', '焊线3', '焊线4', '焊线5', '焊线6']

LJW_UPH_BENCHMARK = {
    'DB': {
        '单芯工艺': {'theoretical_uph': 45000, 'actual_shift_cap': 300000, 'shift_hours': 12},
        '双芯工艺': {'theoretical_uph': 21000, 'actual_shift_cap': 210000, 'shift_hours': 12},
    },
    'WB': {
        '焊线1': {'theoretical_uph': 32900, 'actual_shift_cap': 345000, 'shift_hours': 12},
        '焊线2': {'theoretical_uph': 20000, 'actual_shift_cap': 210000, 'shift_hours': 12},
        '焊线3': {'theoretical_uph': 12900, 'actual_shift_cap': 135000, 'shift_hours': 12},
        '焊线4': {'theoretical_uph': 11000, 'actual_shift_cap': 116000, 'shift_hours': 12},
        '焊线5': {'theoretical_uph': 8850, 'actual_shift_cap': 93000, 'shift_hours': 12},
        '焊线6': {'theoretical_uph': 7600, 'actual_shift_cap': 80000, 'shift_hours': 12},
    },
    'MD': {'default': {'theoretical_uph': 220000, 'actual_shift_cap': 2000000, 'shift_hours': 12}},
    'OVEN': {'default': {'theoretical_uph': 25000, 'actual_shift_cap': 240000, 'shift_hours': 12}},
    'TP': {'default': {'theoretical_uph': 208333, 'actual_shift_cap': 5000000, 'shift_hours': 24}},
    'CP': {'default': {'theoretical_uph': 330000, 'actual_shift_cap': 3000000, 'shift_hours': 12}},
    'TS': {'default': {'theoretical_uph': 30000, 'actual_shift_cap': 250000, 'shift_hours': 12}},
}


def _build_machines(scenario_id: str, snapshot: datetime) -> list[dict[str, Any]]:
    station_counts = [
        ('DB', 8, ['SOT-23-13R', 'TO-220CM', 'QFN-48', 'SOP-16']),
        ('WB', 20, ['SOT-23-13R', 'TO-220CM', 'QFN-48', 'SOP-16']),
        ('MD', 1, ['SOT-23-13R', 'TO-220CM', 'QFN-48', 'SOP-16']),
        ('OVEN', 2, ['TO-220CM', 'QFN-48']),
        ('TP', 1, ['SOT-23-13R', 'TO-220CM', 'SOP-16']),
        ('CP', 1, ['SOT-23-13R', 'TO-220CM', 'QFN-48', 'SOP-16']),
        ('TS', 10, ['SOT-23-13R', 'TO-220CM', 'QFN-48', 'SOP-16']),
    ]
    machines = []
    for station, count, pkgs in station_counts:
        for idx in range(1, count + 1):
            mid = f'{station}{idx:02d}'
            qualified = list(pkgs)
            # WB 20 台设备按工艺分组覆盖（部分通用、部分专机）
            if station == 'WB' and 1 <= idx <= 4:
                qualified = ['SOT-23-13R', 'SOP-16']
            elif station == 'WB' and 17 <= idx <= 20:
                qualified = ['TO-220CM', 'QFN-48']

            status = '可用'
            pm_windows = []
            if scenario_id == 'machine_down' and mid in ('WB02', 'TS01'):
                status = '停机'
            elif idx == 3 and station in ('DB', 'WB'):
                pm_start = snapshot + timedelta(hours=18)
                pm_windows.append({
                    'start': pm_start.isoformat(timespec='minutes'),
                    'end': (pm_start + timedelta(hours=2)).isoformat(timespec='minutes'),
                    'reason': '例行保养 (PM)',
                })

            uph_configs = {}
            uph_by_package = {}
            if station == 'DB':
                for proc in DB_PROCESSES:
                    spec = LJW_UPH_BENCHMARK['DB'][proc]
                    eff_uph = round(spec['actual_shift_cap'] / spec['shift_hours'], 1)
                    uph_configs[proc] = {
                        'process_label': proc,
                        'supported': True,
                        'theoretical_uph': spec['theoretical_uph'],
                        'actual_shift_cap': spec['actual_shift_cap'],
                        'shift_hours': spec['shift_hours'],
                        'effective_uph': eff_uph,
                    }
                    uph_by_package[proc] = eff_uph
            elif station == 'WB':
                # 模拟部分焊线机不支持高难度焊线（如 WB01~WB04 仅支持焊线1~4，不支持焊线5~6）
                for proc in WB_PROCESSES:
                    spec = LJW_UPH_BENCHMARK['WB'][proc]
                    eff_uph = round(spec['actual_shift_cap'] / spec['shift_hours'], 1)
                    is_supported = not (1 <= idx <= 4 and proc in ('焊线5', '焊线6'))
                    uph_configs[proc] = {
                        'process_label': proc,
                        'supported': is_supported,
                        'theoretical_uph': spec['theoretical_uph'],
                        'actual_shift_cap': spec['actual_shift_cap'],
                        'shift_hours': spec['shift_hours'],
                        'effective_uph': eff_uph,
                    }
                    uph_by_package[proc] = eff_uph
            else:
                for p in qualified:
                    spec = LJW_UPH_BENCHMARK[station]['default']
                    eff_uph = round(spec['actual_shift_cap'] / spec['shift_hours'], 1)
                    uph_configs[p] = {
                        'process_label': p,
                        'supported': True,
                        'theoretical_uph': spec['theoretical_uph'],
                        'actual_shift_cap': spec['actual_shift_cap'],
                        'shift_hours': spec['shift_hours'],
                        'effective_uph': eff_uph,
                    }
                    uph_by_package[p] = eff_uph

            machines.append({
                'id': mid,
                'station': station,
                'status': status,
                'qualified_packages': qualified,
                'uph_by_package': uph_by_package,
                'uph_configs': uph_configs,
                'batch_capacity': 4 if station == 'OVEN' else 1,
                'is_outsourcing': station == 'TP',
                'pm_windows': pm_windows,
            })
    return machines


def build_mock_scenario(scenario_id: str = 'standard_mix') -> dict[str, Any]:
    """生成指定演示剧本的完整本地模拟数据集。"""
    rng = random.Random(20261212 + sum(ord(c) for c in scenario_id))
    snapshot = datetime(2026, 12, 12, 8, 0, 0)
    machines = _build_machines(scenario_id, snapshot)

    pkgs = list(PACKAGE_ROUTINGS.keys())
    if scenario_id == 'setup_heavy':
        order_count = 20
        pkg_seq = [pkgs[i % len(pkgs)] for i in range(order_count)]
    elif scenario_id == 'rush_order':
        order_count = 16
        pkg_seq = [rng.choice(pkgs) for _ in range(order_count)]
    elif scenario_id == 'machine_down':
        order_count = 15
        pkg_seq = sorted([pkgs[i % len(pkgs)] for i in range(order_count)])
    else:
        order_count = 14
        pkg_seq = sorted([pkgs[i % len(pkgs)] for i in range(order_count)])

    # 构建“客户订单 (1) -> 制造单 (N)”一对多关系（订单号如 SO261201，制造单号如 MO2612-001）
    customers = ['华微电子', '智芯半导', '芯联微', '长电生态', '锐捷光电']
    sales_orders = []
    so_count = max(4, (order_count + 1) // 2)
    for si in range(so_count):
        sales_orders.append({
            'sales_order': f'SO2612{si + 1:02d}',
            'customer': customers[si % len(customers)],
        })

    orders = []
    for i in range(order_count):
        pkg = pkg_seq[i]
        lot_size = PACKAGE_ROUTINGS[pkg]['lot_size']
        if scenario_id == 'setup_heavy':
            qty = round(lot_size * rng.choice([0.45, 0.55, 0.65]))
        else:
            # 一部分数量小于等于 lot_size（不拆批），一部分大于 lot_size（拆分为多批）
            qty = round(lot_size * rng.choice([0.6, 0.85, 1.3, 1.8]))
        release_offset = rng.choice([0, 0, 1, 2, 4, 6, 8])
        if scenario_id == 'rush_order' and i >= order_count - 4:
            due_hours = rng.choice([46, 50, 54])
            priority = 95 - (order_count - 1 - i) * 3
            is_rush = True
        elif scenario_id == 'rush_order':
            due_hours = rng.randint(60, 96)
            priority = rng.choice([40, 50, 60, 70, 80])
            is_rush = False
        elif scenario_id == 'setup_heavy':
            due_hours = rng.randint(42, 56)
            priority = rng.choice([40, 50, 60, 70, 80])
            is_rush = False
        elif scenario_id == 'machine_down':
            due_hours = rng.randint(58, 86)
            priority = rng.choice([40, 50, 60, 70, 80])
            is_rush = False
        else:
            due_hours = rng.randint(58, 90)
            priority = rng.choice([40, 50, 60, 70, 80])
            is_rush = False

        so = sales_orders[i % len(sales_orders)]
        # 同封装不同制造单可指定不同的 DB（单芯/双芯）与 WB（焊线1~6）工艺
        db_proc = '单芯工艺' if pkg in ('SOT-23-13R', 'SOP-16') and i % 3 != 0 else rng.choice(DB_PROCESSES)
        wb_proc = '焊线5' if (pkg == 'SOT-23-13R' and i == 0) else rng.choice(WB_PROCESSES)
        orders.append({
            'sales_order': so['sales_order'],
            'order_code': f'MO2612-{i + 1:03d}',
            'customer': so['customer'],
            'package': pkg,
            'db_process': db_proc,
            'wb_process': wb_proc,
            'qty': qty,
            'release_time': (snapshot + timedelta(hours=release_offset)).isoformat(timespec='minutes'),
            'due_time': (snapshot + timedelta(hours=due_hours)).isoformat(timespec='minutes'),
            'priority': priority,
            'is_rush': is_rush,
        })

    # 生成在制 WIP（占用部分机台初期产能，且体现运行中进度与后续排程衔接）
    wip = [
        {
            'lot_id': 'MO2612-901-001',
            'order_code': 'MO2612-901',
            'package': 'SOT-23-13R',
            'station': 'DB',
            'machine': 'DB01',
            'qty': 48000,
            'start_time': (snapshot - timedelta(hours=1, minutes=15)).isoformat(timespec='minutes'),
            'end_time': (snapshot + timedelta(minutes=45)).isoformat(timespec='minutes'),
        },
        {
            'lot_id': 'MO2612-902-001',
            'order_code': 'MO2612-902',
            'package': 'SOP-16',
            'station': 'DB',
            'machine': 'DB04',
            'qty': 36000,
            'start_time': (snapshot - timedelta(minutes=50)).isoformat(timespec='minutes'),
            'end_time': (snapshot + timedelta(minutes=40)).isoformat(timespec='minutes'),
        },
        {
            'lot_id': 'MO2612-903-001',
            'order_code': 'MO2612-903',
            'package': 'QFN-48',
            'station': 'WB',
            'machine': 'WB06',
            'qty': 25000,
            'start_time': (snapshot - timedelta(hours=1, minutes=30)).isoformat(timespec='minutes'),
            'end_time': (snapshot + timedelta(hours=1, minutes=25)).isoformat(timespec='minutes'),
        },
        {
            'lot_id': 'MO2612-904-001',
            'order_code': 'MO2612-904',
            'package': 'SOT-23-13R',
            'station': 'MD',
            'machine': 'MD01',
            'qty': 90000,
            'start_time': (snapshot - timedelta(minutes=25)).isoformat(timespec='minutes'),
            'end_time': (snapshot + timedelta(minutes=15)).isoformat(timespec='minutes'),
        },
        {
            'lot_id': 'MO2612-905-001',
            'order_code': 'MO2612-905',
            'package': 'TO-220CM',
            'station': 'TS',
            'machine': 'TS02',
            'qty': 32000,
            'start_time': (snapshot - timedelta(hours=1)).isoformat(timespec='minutes'),
            'end_time': (snapshot + timedelta(hours=1, minutes=30)).isoformat(timespec='minutes'),
        },
    ]
    for w in wip:
        for m in machines:
            if m['id'] == w['machine'] and m['status'] == '可用':
                m['status'] = '运行中'

    meta = next((s for s in DEMO_SCENARIOS if s['id'] == scenario_id), DEMO_SCENARIOS[0])
    exception_logs = _build_mock_exceptions(snapshot, machines, scenario_id)
    return {
        'scenario_id': scenario_id,
        'scenario_name': meta['name'],
        'source_type': 'mock_sandbox',
        'snapshot': snapshot.isoformat(timespec='minutes'),
        'routings': deepcopy(PACKAGE_ROUTINGS),
        'machines': machines,
        'orders': orders,
        'wip': wip,
        'exception_logs': exception_logs,
        'setup_matrix': [
            {'from': k[0], 'to': k[1], 'minutes': v}
            for k, v in DEFAULT_SETUP_MINUTES.items()
        ],
    }


def _build_mock_exceptions(snapshot: datetime, machines: list[dict[str, Any]], scenario_id: str) -> list[dict[str, Any]]:
    """生成本周及本月模拟历史异常记录，便于异常中心统计与设备改进分析。"""
    sample_events = [
        (1, '在制延迟', 'MO2612-890-001', 'DB02', 45, '固晶吸嘴堵塞微调', 3, 7, -6.2),
        (2, '机台故障', 'WB02', 'WB02', 120, '焊线机台超声异常停机', 5, 14, -12.5),
        (4, '在制延迟', 'MO2612-875-001', 'TS01', 35, '编带机卡料处理', 2, 4, 0.0),
        (6, '机台故障', 'WB02', 'WB02', 90, '温控告警临时停机检修', 4, 11, -7.1),
        (9, '紧急插单', 'MO2612-860', 'CP01', 0, 'VIP客户临时加急插单', 4, 12, -5.0),
        (14, '机台故障', 'TS01', 'TS01', 150, '测试头接触不良更换', 6, 15, -14.0),
        (19, '在制延迟', 'MO2612-841-002', 'MD01', 50, '塑封模腔清理延误', 4, 9, -6.5),
        (24, '机台故障', 'DB03', 'DB03', 80, '点胶阀压力波动停机', 3, 6, 0.0),
    ]
    logs = []
    for idx, (days_ago, etype, target, mid, mins, reason, aff_orders, aff_tasks, otd_d) in enumerate(sample_events, 1):
        ts = snapshot - timedelta(days=days_ago, hours=idx % 5)
        logs.append({
            'id': f'EXC-{idx:03d}',
            'occurred_at': ts.isoformat(timespec='minutes'),
            'type': etype,
            'target': target,
            'machine_id': mid,
            'delay_minutes': mins,
            'reason': reason,
            'affected_orders': aff_orders,
            'affected_tasks': aff_tasks,
            'otd_delta': otd_d,
        })
    return logs


# ---------------------------------------------------------------------------
# 2. 核心排产算法引擎 (M3)
# ---------------------------------------------------------------------------

def _parse_dt(val: str) -> datetime:
    return datetime.fromisoformat(val)


def _split_batches(orders: list[dict[str, Any]], routings: dict[str, Any]) -> list[dict[str, Any]]:
    batches = []
    for order in orders:
        pkg = order['package']
        db_proc = order.get('db_process', '单芯工艺')
        wb_proc = order.get('wb_process', '焊线1')
        lot_size = max(1, int(routings[pkg]['lot_size']))
        total = int(order['qty'])
        if total <= lot_size:
            # 数量不超过拆批上限时不拆批，整单作为一个制造单批次
            batches.append({
                'lot_id': f"{order['order_code']}-001",
                'sales_order': order.get('sales_order', order['order_code']),
                'order_code': order['order_code'],
                'customer': order.get('customer', ''),
                'package': pkg,
                'db_process': db_proc,
                'wb_process': wb_proc,
                'qty': total,
                'release_time': _parse_dt(order['release_time']),
                'due_time': _parse_dt(order['due_time']),
                'priority': int(order.get('priority', 50)),
                'is_rush': bool(order.get('is_rush', False)),
                'steps': list(routings[pkg]['steps']),
            })
            continue
        idx = 1
        offset = 0
        while offset < total:
            q = min(lot_size, total - offset)
            batches.append({
                'lot_id': f"{order['order_code']}-{idx:03d}",
                'sales_order': order.get('sales_order', order['order_code']),
                'order_code': order['order_code'],
                'customer': order.get('customer', ''),
                'package': pkg,
                'db_process': db_proc,
                'wb_process': wb_proc,
                'qty': q,
                'release_time': _parse_dt(order['release_time']),
                'due_time': _parse_dt(order['due_time']),
                'priority': int(order.get('priority', 50)),
                'is_rush': bool(order.get('is_rush', False)),
                'steps': list(routings[pkg]['steps']),
            })
            offset += q
            idx += 1
    return batches


def _avoid_pm(start: datetime, duration: timedelta, pm_windows: list[dict[str, Any]]) -> datetime:
    cur = start
    for pm in sorted(pm_windows, key=lambda x: x['start']):
        p_s = _parse_dt(pm['start'])
        p_e = _parse_dt(pm['end'])
        if cur < p_e and (cur + duration) > p_s:
            cur = p_e
    return cur


def run_aps_schedule(
    dataset: dict[str, Any],
    strategy: str = 'balanced',
    pinned_tasks: list[dict[str, Any]] | None = None,
    manual_overrides: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行多封装有限产能全流程排产。

    strategy:
      - edd: 最早交期与优先级优先
      - min_setup: 最小换型优先（同机台聚合相同封装）
      - balanced: 综合均衡（交期 + 换型 + 负载均衡）
      - bottleneck: 瓶颈工站保护优先（WB/TS 高优批次先行）
    """
    snapshot = _parse_dt(dataset['snapshot'])
    routings = dataset['routings']
    setup_map = {
        (x['from'], x['to']): int(x['minutes'])
        for x in dataset.get('setup_matrix', [])
    } or DEFAULT_SETUP_MINUTES
    machines_by_station: dict[str, list[dict[str, Any]]] = defaultdict(list)
    machine_map = {}
    for m in dataset['machines']:
        machine_map[m['id']] = m
        if m['status'] != '停机' and m['status'] != '锁定':
            machines_by_station[m['station']].append(m)

    batches = _split_batches(dataset['orders'], routings)
    pinned_map = {(t['lot_id'], t['station']): t for t in (pinned_tasks or [])}
    overrides = manual_overrides or {}

    # 机台状态追踪：可用时间 & 上一次加工的封装（用于算换型）
    machine_free: dict[str, datetime] = {m['id']: snapshot for m in dataset['machines']}
    machine_last_pkg: dict[str, str | None] = {m['id']: None for m in dataset['machines']}

    for w in dataset.get('wip', []):
        mid = w['machine']
        w_end = _parse_dt(w['end_time'])
        if mid in machine_free and w_end > machine_free[mid]:
            machine_free[mid] = w_end
            machine_last_pkg[mid] = w['package']

    # TP 外协每日额度跟踪: (machine_id, date) -> qty
    tp_daily_used: dict[tuple[str, Any], int] = defaultdict(int)

    # 批次当前就绪时间（随着工序推进更新）
    lot_ready: dict[str, datetime] = {b['lot_id']: b['release_time'] for b in batches}
    batch_map = {b['lot_id']: b for b in batches}

    tasks: list[dict[str, Any]] = []
    unscheduled: list[dict[str, Any]] = []

    # 逐工站拓扑推进（半导体封测工序顺序为 STATIONS_ORDER 的子序列）
    for station in STATIONS_ORDER:
        station_batches = [b for b in batches if station in b['steps']]
        if not station_batches:
            continue

        avail_machines = machines_by_station.get(station, [])
        if not avail_machines:
            for b in station_batches:
                unscheduled.append({
                    'lot_id': b['lot_id'],
                    'order_code': b['order_code'],
                    'package': b['package'],
                    'station': station,
                    'qty': b['qty'],
                    'reason': f'工站 {station} 当前无可用设备（全部停机或锁定）',
                })
            continue

        pending = list(station_batches)

        # 先处理被锁定 (Pinned) 的任务
        remaining = []
        for b in pending:
            key = (b['lot_id'], station)
            if key in pinned_map:
                pt = pinned_map[key]
                t_start = _parse_dt(pt['start_time'])
                t_end = _parse_dt(pt['end_time'])
                mid = pt['machine']
                if mid in machine_free and t_end > machine_free[mid]:
                    machine_free[mid] = t_end
                    machine_last_pkg[mid] = b['package']
                lot_ready[b['lot_id']] = t_end
                tasks.append({**pt, 'pinned': True})
            else:
                remaining.append(b)
        pending = remaining

        # 动态派工循环
        while pending:
            best_choice = None

            for b in pending:
                lid = b['lot_id']
                pkg = b['package']
                ready = lot_ready[lid]

                # 过滤有资质且支持该批次 DB/WB 工艺的机台
                proc_key = b['db_process'] if station == 'DB' else (b['wb_process'] if station == 'WB' else pkg)

                def _machine_supports(mach: dict[str, Any]) -> bool:
                    if pkg not in mach['qualified_packages']:
                        return False
                    cfg = mach.get('uph_configs', {}).get(proc_key)
                    if cfg is not None and not cfg.get('supported', True):
                        return False
                    return proc_key in mach.get('uph_configs', {}) or pkg in mach.get('uph_by_package', {})

                override_key = f"{lid}@{station}"
                forced_machine = overrides.get(override_key, {}).get('machine')
                candidate_machines = [
                    m for m in avail_machines
                    if _machine_supports(m) and (not forced_machine or m['id'] == forced_machine)
                ]
                if not candidate_machines:
                    candidate_machines = [m for m in avail_machines if _machine_supports(m)]

                for m in candidate_machines:
                    mid = m['id']
                    cfg = m.get('uph_configs', {}).get(proc_key)
                    uph = cfg['effective_uph'] if cfg else m['uph_by_package'].get(pkg, 20000)
                    if station == 'TP':
                        # TP 按天发料，24 小时回厂（按 24 小时实际产能限额）
                        tp_cap = cfg['actual_shift_cap'] if cfg else uph * 24
                        cur_day = max(ready, snapshot)
                        while tp_daily_used[(mid, cur_day.date())] + b['qty'] > tp_cap:
                            cur_day = datetime.combine(cur_day.date() + timedelta(days=1), datetime.min.time())
                        start_dt = cur_day
                        setup_min = 0
                        proc_min = 24 * 60
                        end_dt = start_dt + timedelta(hours=24)
                    else:
                        setup_min = _setup_time(station, machine_last_pkg[mid], pkg, setup_map)
                        proc_min = max(15, round(b['qty'] / uph * 60))
                        total_dur = timedelta(minutes=setup_min + proc_min)
                        raw_start = max(ready, machine_free[mid])
                        if override_key in overrides and overrides[override_key].get('start_time'):
                            raw_start = max(raw_start, _parse_dt(overrides[override_key]['start_time']))
                        start_dt = _avoid_pm(raw_start, total_dur, m.get('pm_windows', []))
                        end_dt = start_dt + total_dur

                    # 计算策略评分（越小越优先）：以实际可开工时间为基准，避免空等未到达批次
                    due_hours = (b['due_time'] - snapshot).total_seconds() / 3600
                    start_hours = (start_dt - snapshot).total_seconds() / 3600
                    end_hours = (end_dt - snapshot).total_seconds() / 3600
                    rush_bonus = -18 if b['is_rush'] else 0
                    prio_bonus = -b['priority'] * 0.08

                    if strategy == 'edd':
                        # 交期优先（Slack/EDD）：强化紧交期与急单权重，同时保留完工时间与基础换型抑制，避免单机反复换线拖垮交期
                        score = (start_hours * 1.05 + end_hours * 0.35 + due_hours * 0.70 + setup_min * 0.12 + prio_bonus + rush_bonus, due_hours)
                    elif strategy == 'min_setup':
                        same_pkg = 0 if machine_last_pkg[mid] == pkg else 1
                        score = (start_hours * 1.0 + end_hours * 0.25 + same_pkg * 1.5 + setup_min * 0.25 + due_hours * 0.35 + prio_bonus + rush_bonus, setup_min)
                    elif strategy == 'bottleneck':
                        bn_weight = 1.4 if station in ('WB', 'CP', 'TS') else 1.0
                        score = (start_hours * 1.0 + end_hours * 0.4 * bn_weight + due_hours * 0.45 + prio_bonus + rush_bonus, setup_min)
                    else:  # balanced
                        score = (
                            start_hours * 1.05 + end_hours * 0.35 + due_hours * 0.45 + setup_min * 0.15 + prio_bonus + rush_bonus,
                            setup_min,
                        )

                    if best_choice is None or score < best_choice['score']:
                        best_choice = {
                            'score': score,
                            'batch': b,
                            'machine': m,
                            'start_dt': start_dt,
                            'end_dt': end_dt,
                            'setup_min': setup_min,
                            'proc_min': proc_min,
                        }

            if best_choice is None:
                # 剩余批次无资质设备
                for b in pending:
                    unscheduled.append({
                        'lot_id': b['lot_id'],
                        'order_code': b['order_code'],
                        'package': b['package'],
                        'station': station,
                        'qty': b['qty'],
                        'reason': f"工站 {station} 缺乏支持 {b['package']} 的可用设备",
                    })
                break

            b = best_choice['batch']
            m = best_choice['machine']
            mid = m['id']
            s_dt = best_choice['start_dt']
            e_dt = best_choice['end_dt']
            setup_min = best_choice['setup_min']
            proc_min = best_choice['proc_min']

            # OVEN 合批处理：如果当前选定的是 OVEN，尝试拉取同封装已就绪批次共炉（最多 batch_capacity 个）
            co_batches = [b]
            if station == 'OVEN' and m.get('batch_capacity', 1) > 1:
                for cand in pending:
                    if cand is not b and cand['package'] == b['package'] and lot_ready[cand['lot_id']] <= s_dt:
                        co_batches.append(cand)
                        if len(co_batches) >= m['batch_capacity']:
                            break

            for idx_cb, cb in enumerate(co_batches):
                cb_setup = setup_min if idx_cb == 0 else 0
                cb_task_id = f"{cb['lot_id']}@{station}"
                proc_label = cb['db_process'] if station == 'DB' else (cb['wb_process'] if station == 'WB' else cb['package'])
                tasks.append({
                    'task_id': cb_task_id,
                    'sales_order': cb.get('sales_order', cb['order_code']),
                    'order_code': cb['order_code'],
                    'lot_id': cb['lot_id'],
                    'customer': cb['customer'],
                    'package': cb['package'],
                    'process_spec': proc_label,
                    'db_process': cb['db_process'],
                    'wb_process': cb['wb_process'],
                    'station': station,
                    'machine': mid,
                    'qty': cb['qty'],
                    'priority': cb['priority'],
                    'is_rush': cb['is_rush'],
                    'setup_minutes': cb_setup,
                    'process_minutes': proc_min,
                    'start_time': s_dt.isoformat(timespec='minutes'),
                    'setup_end_time': (s_dt + timedelta(minutes=cb_setup)).isoformat(timespec='minutes'),
                    'end_time': e_dt.isoformat(timespec='minutes'),
                    'is_batched': len(co_batches) > 1,
                    'pinned': False,
                })
                lot_ready[cb['lot_id']] = e_dt
                pending.remove(cb)

            if station == 'TP':
                tp_daily_used[(mid, s_dt.date())] += b['qty']
            else:
                machine_free[mid] = e_dt
                machine_last_pkg[mid] = b['package']

    # 汇总订单交付与 KPI (M7)
    order_delivery = _compute_order_delivery(dataset['orders'], batches, lot_ready, tasks)
    station_metrics = _compute_station_metrics(dataset['machines'], tasks, dataset.get('wip', []), snapshot)
    kpis = _compute_kpis(order_delivery, station_metrics, tasks, unscheduled, snapshot)
    machine_board = _compute_machine_board(dataset['machines'], dataset.get('wip', []), tasks, snapshot)

    return {
        'strategy': strategy,
        'snapshot': dataset['snapshot'],
        'scenario_id': dataset.get('scenario_id', 'custom'),
        'scenario_name': dataset.get('scenario_name', '当前数据集'),
        'tasks': tasks,
        'unscheduled': unscheduled,
        'order_delivery': order_delivery,
        'station_metrics': station_metrics,
        'machine_board': machine_board,
        'kpis': kpis,
    }


def _compute_machine_board(
    machines: list[dict[str, Any]],
    wip: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    snapshot: datetime,
) -> dict[str, dict[str, Any]]:
    """计算每台设备的实时运行状态、当前在制批次进度百分比及下一步排程批次。"""
    wip_by_m = {w['machine']: w for w in wip}
    tasks_by_m: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in tasks:
        tasks_by_m[t['machine']].append(t)
    for m_tasks in tasks_by_m.values():
        m_tasks.sort(key=lambda x: x['start_time'])

    board: dict[str, dict[str, Any]] = {}
    for m in machines:
        mid = m['id']
        raw_status = m['status']
        if raw_status == '停机':
            display_status = '故障中'
        elif raw_status in ('生产中', '运行中'):
            display_status = '运行中'
        elif raw_status == '可用':
            display_status = '空闲'
        else:
            display_status = raw_status

        cur_lot = None
        cur_pkg = None
        progress_pct = 0
        w = wip_by_m.get(mid)
        if w and display_status == '运行中':
            ws = _parse_dt(w['start_time'])
            we = _parse_dt(w['end_time'])
            total_sec = max(1.0, (we - ws).total_seconds())
            elapsed_sec = max(0.0, (snapshot - ws).total_seconds())
            progress_pct = min(99, max(5, round(elapsed_sec / total_sec * 100)))
            cur_lot = w['lot_id']
            cur_pkg = w['package']

        next_task = tasks_by_m.get(mid, [None])[0]
        board[mid] = {
            'display_status': display_status,
            'current_lot': cur_lot,
            'current_package': cur_pkg,
            'progress_pct': progress_pct,
            'next_lot': next_task['lot_id'] if next_task else None,
            'next_package': next_task['package'] if next_task else None,
            'next_start': next_task['start_time'] if next_task else None,
        }
    return board


def _compute_order_delivery(
    orders: list[dict[str, Any]],
    batches: list[dict[str, Any]],
    lot_ready: dict[str, datetime],
    tasks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    lots_by_order = defaultdict(list)
    for b in batches:
        lots_by_order[b['order_code']].append(b)

    tasks_by_order = defaultdict(list)
    tasks_by_lot = defaultdict(list)
    for t in tasks:
        tasks_by_order[t['order_code']].append(t)
        tasks_by_lot[t['lot_id']].append(t)

    delivery = []
    for o in orders:
        oc = o['order_code']
        order_batches = lots_by_order[oc]
        lots = [b['lot_id'] for b in order_batches]
        end_dt = max((lot_ready[l] for l in lots), default=_parse_dt(o['release_time']))
        due_dt = _parse_dt(o['due_time'])
        delay_hours = round(max(0.0, (end_dt - due_dt).total_seconds() / 3600), 1)
        on_time = end_dt <= due_dt

        lot_details = []
        for b in order_batches:
            lid = b['lot_id']
            l_end = lot_ready[lid]
            l_delay = round(max(0.0, (l_end - due_dt).total_seconds() / 3600), 1)
            l_tasks = sorted(tasks_by_lot.get(lid, []), key=lambda x: x['start_time'])
            first_start = l_tasks[0]['start_time'] if l_tasks else o['release_time']
            last_machine = l_tasks[-1]['machine'] if l_tasks else '-'
            lot_details.append({
                'lot_id': lid,
                'qty': b['qty'],
                'planned_start': first_start,
                'estimated_finish': l_end.isoformat(timespec='minutes'),
                'on_time': l_end <= due_dt,
                'delay_hours': l_delay,
                'last_machine': last_machine,
                'step_count': len(l_tasks),
            })

        # 诊断逾期根因
        root_cause = '按期交付'
        if not on_time:
            otasks = tasks_by_order[oc]
            setup_sum = sum(t['setup_minutes'] for t in otasks)
            if setup_sum >= 90:
                root_cause = f'多站换型累计耗时 {setup_sum} 分钟'
            elif _parse_dt(o['release_time']) > due_dt - timedelta(hours=30):
                root_cause = '发料时间距交期过近（缓冲不足）'
            else:
                root_cause = 'WB/TS 瓶颈工站排队等待'

        delivery.append({
            'sales_order': o.get('sales_order', oc),
            'order_code': oc,
            'customer': o.get('customer', ''),
            'package': o['package'],
            'db_process': o.get('db_process', '单芯工艺'),
            'wb_process': o.get('wb_process', '焊线1'),
            'qty': o['qty'],
            'lot_count': len(lots),
            'is_split': len(lots) > 1,
            'lots': lot_details,
            'priority': o['priority'],
            'is_rush': bool(o.get('is_rush', False)),
            'release_time': o['release_time'],
            'due_time': o['due_time'],
            'estimated_finish': end_dt.isoformat(timespec='minutes'),
            'on_time': on_time,
            'delay_hours': delay_hours,
            'root_cause': root_cause,
        })
    return delivery


def _compute_station_metrics(
    machines: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    wip: list[dict[str, Any]],
    snapshot: datetime,
) -> list[dict[str, Any]]:
    if tasks:
        max_end = max(_parse_dt(t['end_time']) for t in tasks)
        horizon_min = max(60.0, (max_end - snapshot).total_seconds() / 60)
    else:
        horizon_min = 48 * 60.0

    machines_by_st = defaultdict(list)
    for m in machines:
        machines_by_st[m['station']].append(m)

    tasks_by_st = defaultdict(list)
    for t in tasks:
        tasks_by_st[t['station']].append(t)

    metrics = []
    for st in STATIONS_ORDER:
        ms = machines_by_st.get(st, [])
        avail_count = sum(1 for m in ms if m['status'] not in ('停机', '锁定'))
        st_tasks = tasks_by_st.get(st, [])
        proc_min = sum(t['process_minutes'] for t in st_tasks)
        setup_min = sum(t['setup_minutes'] for t in st_tasks)
        # 有效负荷率估算（TP 按自然日外协不按机台小时占比）
        if st == 'TP':
            util = min(100.0, round(len(st_tasks) * 14.0, 1)) if avail_count else 0.0
        else:
            cap_min = max(1.0, avail_count * horizon_min)
            util = min(100.0, round((proc_min + setup_min) / cap_min * 100, 1))

        metrics.append({
            'station': st,
            'station_name': STATION_NAMES.get(st, st),
            'total_machines': len(ms),
            'available_machines': avail_count,
            'task_count': len(st_tasks),
            'process_hours': round(proc_min / 60, 1),
            'setup_hours': round(setup_min / 60, 1),
            'setup_count': sum(1 for t in st_tasks if t['setup_minutes'] > 0),
            'utilization': util,
            'is_bottleneck': util >= 78.0 and st != 'TP',
        })
    return metrics


def _compute_kpis(
    order_delivery: list[dict[str, Any]],
    station_metrics: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    unscheduled: list[dict[str, Any]],
    snapshot: datetime,
) -> dict[str, Any]:
    total_orders = len(order_delivery)
    on_time_orders = sum(1 for o in order_delivery if o['on_time'])
    otd_rate = round((on_time_orders / total_orders * 100) if total_orders else 100.0, 1)
    late_orders = total_orders - on_time_orders
    max_delay = max((o['delay_hours'] for o in order_delivery), default=0.0)
    total_setup_min = sum(t['setup_minutes'] for t in tasks)
    setup_count = sum(1 for t in tasks if t['setup_minutes'] > 0)
    makespan_hours = 0.0
    if tasks:
        max_end = max(_parse_dt(t['end_time']) for t in tasks)
        makespan_hours = round((max_end - snapshot).total_seconds() / 3600, 1)

    non_tp = [s for s in station_metrics if s['station'] != 'TP' and s['total_machines'] > 0]
    avg_util = round(sum(s['utilization'] for s in non_tp) / len(non_tp), 1) if non_tp else 0.0
    bottleneck = max(non_tp, key=lambda s: s['utilization'], default=None)

    return {
        'total_orders': total_orders,
        'on_time_orders': on_time_orders,
        'late_orders': late_orders,
        'otd_rate': otd_rate,
        'max_delay_hours': max_delay,
        'total_tasks': len(tasks),
        'unscheduled_count': len(unscheduled),
        'makespan_hours': makespan_hours,
        'total_setup_hours': round(total_setup_min / 60, 1),
        'setup_count': setup_count,
        'avg_utilization': avg_util,
        'bottleneck_station': bottleneck['station'] if bottleneck else '-',
        'bottleneck_util': bottleneck['utilization'] if bottleneck else 0.0,
    }


# ---------------------------------------------------------------------------
# 3. 动态异常重排与影响范围分析 (M5) & What-If 对比 (M6)
# ---------------------------------------------------------------------------

def analyze_impact(prev_plan: dict[str, Any] | None, new_plan: dict[str, Any], event_title: str) -> dict[str, Any]:
    if not prev_plan:
        return {
            'event_title': event_title,
            'has_baseline': False,
            'otd_delta': 0.0,
            'makespan_delta': 0.0,
            'delayed_orders': [],
            'improved_orders': [],
            'affected_tasks': [],
        }

    prev_orders = {o['order_code']: o for o in prev_plan['order_delivery']}
    delayed = []
    improved = []

    def _delivery_status(before: bool, after: bool) -> str:
        """交期状态迁移：仍按期 / 原逾期 / 转为逾期 / 转为按期"""
        if before and after:
            return 'remains_on_time'
        if before:
            return 'became_late'
        if after:
            return 'became_on_time'
        return 'remains_late'

    for o in new_plan['order_delivery']:
        oc = o['order_code']
        if oc not in prev_orders:
            continue
        old_end = _parse_dt(prev_orders[oc]['estimated_finish'])
        new_end = _parse_dt(o['estimated_finish'])
        diff_h = round((new_end - old_end).total_seconds() / 3600, 1)
        if diff_h > 0.2:
            delayed.append({
                'order_code': oc,
                'package': o['package'],
                'delta_hours': diff_h,
                'status': _delivery_status(prev_orders[oc]['on_time'], o['on_time']),
                'prev_finish': prev_orders[oc]['estimated_finish'],
                'new_finish': o['estimated_finish'],
            })
        elif diff_h < -0.2:
            improved.append({
                'order_code': oc,
                'package': o['package'],
                'delta_hours': diff_h,
                'status': _delivery_status(prev_orders[oc]['on_time'], o['on_time']),
                'prev_finish': prev_orders[oc]['estimated_finish'],
                'new_finish': o['estimated_finish'],
            })

    # 工序级影响对比：找出时间推迟或变更机台的后续工序
    prev_tasks = {t['task_id']: t for t in prev_plan.get('tasks', [])}
    affected_tasks = []
    for nt in new_plan.get('tasks', []):
        pt = prev_tasks.get(nt['task_id'])
        if not pt:
            continue
        old_e = _parse_dt(pt['end_time'])
        new_e = _parse_dt(nt['end_time'])
        delta_min = round((new_e - old_e).total_seconds() / 60)
        machine_changed = pt['machine'] != nt['machine']
        if abs(delta_min) >= 5 or machine_changed:
            affected_tasks.append({
                'task_id': nt['task_id'],
                'order_code': nt['order_code'],
                'lot_id': nt['lot_id'],
                'station': nt['station'],
                'package': nt['package'],
                'prev_machine': pt['machine'],
                'new_machine': nt['machine'],
                'prev_start': pt['start_time'],
                'new_start': nt['start_time'],
                'prev_end': pt['end_time'],
                'new_end': nt['end_time'],
                'delta_minutes': delta_min,
                'machine_changed': machine_changed,
            })
    affected_tasks.sort(key=lambda x: (-x['delta_minutes'], x['order_code'], x['station']))

    return {
        'event_title': event_title,
        'has_baseline': True,
        'prev_otd': prev_plan['kpis']['otd_rate'],
        'new_otd': new_plan['kpis']['otd_rate'],
        'otd_delta': round(new_plan['kpis']['otd_rate'] - prev_plan['kpis']['otd_rate'], 1),
        'makespan_delta': round(new_plan['kpis']['makespan_hours'] - prev_plan['kpis']['makespan_hours'], 1),
        'delayed_orders': sorted(delayed, key=lambda x: -x['delta_hours']),
        'improved_orders': improved,
        'affected_tasks': affected_tasks,
    }


def compare_plans(plan_a: dict[str, Any], plan_b: dict[str, Any]) -> dict[str, Any]:
    ka, kb = plan_a['kpis'], plan_b['kpis']
    orders_b = {o['order_code']: o for o in plan_b['order_delivery']}
    order_diffs = []
    for oa in plan_a['order_delivery']:
        ob = orders_b.get(oa['order_code'])
        if not ob:
            continue
        ta = _parse_dt(oa['estimated_finish'])
        tb = _parse_dt(ob['estimated_finish'])
        diff_h = round((tb - ta).total_seconds() / 3600, 1)
        order_diffs.append({
            'order_code': oa['order_code'],
            'package': oa['package'],
            'due_time': oa['due_time'],
            'finish_a': oa['estimated_finish'],
            'finish_b': ob['estimated_finish'],
            'on_time_a': oa['on_time'],
            'on_time_b': ob['on_time'],
            'diff_hours': diff_h,
        })

    return {
        'plan_a': {'name': plan_a.get('plan_name', plan_a['strategy']), 'kpis': ka},
        'plan_b': {'name': plan_b.get('plan_name', plan_b['strategy']), 'kpis': kb},
        'deltas': {
            'otd_rate': round(kb['otd_rate'] - ka['otd_rate'], 1),
            'late_orders': kb['late_orders'] - ka['late_orders'],
            'makespan_hours': round(kb['makespan_hours'] - ka['makespan_hours'], 1),
            'total_setup_hours': round(kb['total_setup_hours'] - ka['total_setup_hours'], 1),
            'avg_utilization': round(kb['avg_utilization'] - ka['avg_utilization'], 1),
        },
        'order_diffs': sorted(order_diffs, key=lambda x: abs(x['diff_hours']), reverse=True),
    }


# ---------------------------------------------------------------------------
# 4. Excel 报表导出
# ---------------------------------------------------------------------------

def export_plan_excel(plan: dict[str, Any]) -> bytes:
    wb = Workbook()
    head_fill = PatternFill('solid', fgColor='172E37')
    head_font = Font(color='FFFFFF', bold=True)

    ws1 = wb.active
    ws1.title = '计划排程明细'
    h1 = ['客户订单号', '制造单号', '计划批号', '客户', '封装工艺', '工站', '机台/线', '数量', '优先级', '换型(分)', '加工(分)', '开始时间', '结束时间', '锁定']
    ws1.append(h1)
    for t in plan['tasks']:
        ws1.append([
            t.get('sales_order', ''), t['order_code'], t['lot_id'], t.get('customer', ''), t['package'],
            t['station'], t['machine'], t['qty'], t['priority'],
            t['setup_minutes'], t['process_minutes'], t['start_time'], t['end_time'],
            '是' if t.get('pinned') else '否',
        ])

    ws2 = wb.create_sheet('订单交期预测')
    h2 = ['客户订单号', '制造单号', '客户', '封装工艺', '计划数量', '批数', '优先级', '发料时间', '承诺交期', '预计完工', '是否准交', '逾期(小时)', '诊断说明']
    ws2.append(h2)
    for o in plan['order_delivery']:
        ws2.append([
            o.get('sales_order', ''), o['order_code'], o.get('customer', ''), o['package'], o['qty'],
            o['lot_count'], o['priority'], o['release_time'], o['due_time'],
            o['estimated_finish'], '准交' if o['on_time'] else '逾期',
            o['delay_hours'], o['root_cause'],
        ])

    ws3 = wb.create_sheet('工站负荷与瓶颈')
    h3 = ['工站', '工站名称', '总设备', '可用设备', '排产批数', '加工工时(h)', '换型工时(h)', '换型次数', '负荷率(%)', '是否瓶颈']
    ws3.append(h3)
    for s in plan['station_metrics']:
        ws3.append([
            s['station'], s['station_name'], s['total_machines'], s['available_machines'],
            s['task_count'], s['process_hours'], s['setup_hours'], s['setup_count'],
            s['utilization'], '瓶颈预警' if s['is_bottleneck'] else '正常',
        ])

    for ws in wb.worksheets:
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 18

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_dataset_from_customer_files(bom_source: Any, orders_source: Any, source_label: str = '客户历史数据导入') -> dict[str, Any]:
    """解析客户提供的 BOM 列表与订单列表（支持 .xls/.xlsx 路径或 BytesIO），
    自动补齐系统内置的 SOT-23-13R 工艺路线、设备台账、UPH 产能与设备状态。
    """
    import pandas as pd

    try:
        bom_df = pd.read_excel(bom_source)
        ord_df = pd.read_excel(orders_source)
    except ImportError as exc:
        raise ValueError('读取 .xls 老格式文件缺少 xlrd 依赖，请执行 pip install xlrd>=2.0.1，或将文件另存为 .xlsx 后重新上传。') from exc

    # 1. 解析 BOM：建立 产品代码 -> (db_process, wb_process) 映射
    bom_map: dict[str, dict[str, str]] = {}
    for _, row in bom_df.iterrows():
        code = str(row.get('产品代码', '')).strip()
        if not code or code == 'nan':
            continue
        model_name = str(row.get('产品型号', ''))
        die_cnt_raw = row.get('焊片数量', 1)
        try:
            die_cnt = int(float(die_cnt_raw)) if pd.notna(die_cnt_raw) else 1
        except (ValueError, TypeError):
            die_cnt = 1
        db_proc = '双芯工艺' if (die_cnt >= 2 or '双芯' in model_name) else '单芯工艺'

        wire_raw = row.get('焊线线数', 1)
        try:
            wire_num = int(float(wire_raw)) if pd.notna(wire_raw) else 1
        except (ValueError, TypeError):
            wire_num = 1
        wire_num = max(1, min(6, wire_num))
        wb_proc = f'焊线{wire_num}'

        bom_map[code] = {'db_process': db_proc, 'wb_process': wb_proc}

    # 2. 解析订单列表
    orders: list[dict[str, Any]] = []
    min_release: datetime | None = None
    for idx, row in ord_df.iterrows():
        raw_mo = str(row.get('制造单号', '')).replace('\t', '').strip()
        if not raw_mo or raw_mo == 'nan':
            continue
        prod_code = str(row.get('产品代码', '')).strip()
        cust_code = str(row.get('客户代码', '')).strip() or 'CUST'
        pkg = str(row.get('封装形式', '')).strip() or 'SOT-23-13R'
        if pkg not in PACKAGE_ROUTINGS:
            pkg = 'SOT-23-13R'

        qty_k = row.get('产成品数量(K)', 0)
        try:
            qty = max(1000, round(float(qty_k) * 1000))
        except (ValueError, TypeError):
            continue

        order_dt = pd.to_datetime(row.get('下单时间'), errors='coerce')
        rel_dt = pd.to_datetime(row.get('发料时间'), errors='coerce')
        due_dt = pd.to_datetime(row.get('预期交货完成日期'), errors='coerce')

        if pd.isna(rel_dt) and pd.isna(order_dt):
            continue
        if pd.isna(rel_dt):
            rel_dt = order_dt
        elif pd.notna(order_dt) and order_dt > rel_dt:
            rel_dt = order_dt
        rel_py = rel_dt.to_pydatetime().replace(tzinfo=None)

        if pd.isna(due_dt):
            due_py = rel_py + timedelta(days=7)
        else:
            due_py = due_dt.to_pydatetime().replace(tzinfo=None)
            if due_py.hour == 0 and due_py.minute == 0:
                due_py = due_py.replace(hour=23, minute=59)

        if min_release is None or rel_py < min_release:
            min_release = rel_py

        is_rush = (due_py - rel_py) <= timedelta(hours=36)
        priority = 95 if is_rush else 60
        po_val = str(row.get('PO', '')).strip()
        sales_order = po_val if (po_val and po_val != 'nan') else f"SO-{cust_code}-{rel_py.strftime('%y%m')}"

        proc_info = bom_map.get(prod_code, {'db_process': '单芯工艺', 'wb_process': '焊线1'})
        orders.append({
            'sales_order': sales_order,
            'order_code': raw_mo,
            'customer': cust_code,
            'package': pkg,
            'db_process': proc_info['db_process'],
            'wb_process': proc_info['wb_process'],
            'qty': qty,
            'release_time': rel_py.isoformat(timespec='minutes'),
            'due_time': due_py.isoformat(timespec='minutes'),
            'priority': priority,
            'is_rush': is_rush,
        })

    if not orders:
        raise ValueError('未在订单表中解析到有效制造单，请检查表头是否包含「制造单号」「产成品数量(K)」「发料时间」。')

    snapshot = (min_release or datetime(2026, 1, 3, 8, 0)).replace(minute=0, second=0, microsecond=0)
    machines = _build_machines('standard_mix', snapshot)
    return {
        'scenario_id': 'customer_import',
        'scenario_name': source_label,
        'source_type': 'customer_excel',
        'snapshot': snapshot.isoformat(timespec='minutes'),
        'routings': deepcopy(PACKAGE_ROUTINGS),
        'machines': machines,
        'orders': orders,
        'wip': [],
        'exception_logs': [],
        'setup_matrix': [
            {'from': k[0], 'to': k[1], 'minutes': v}
            for k, v in DEFAULT_SETUP_MINUTES.items()
        ],
    }


def compute_exception_summary(dataset: dict[str, Any], period: str = 'month') -> dict[str, Any]:
    """统计本周或本月的异常汇总、受影响工单数及高频异常设备排行。"""
    snap = _parse_dt(dataset['snapshot'])
    days_limit = 7 if period == 'week' else 30
    cutoff = snap - timedelta(days=days_limit)
    all_logs = dataset.get('exception_logs', [])
    logs = [x for x in all_logs if _parse_dt(x['occurred_at']) >= cutoff]
    logs.sort(key=lambda x: x['occurred_at'], reverse=True)

    by_machine: dict[str, dict[str, Any]] = {}
    by_type: dict[str, int] = defaultdict(int)
    for item in logs:
        by_type[item['type']] += 1
        mid = item.get('machine_id') or '-'
        if mid not in by_machine:
            by_machine[mid] = {
                'machine_id': mid,
                'count': 0,
                'total_delay_minutes': 0,
                'affected_orders': 0,
                'affected_tasks': 0,
            }
        by_machine[mid]['count'] += 1
        by_machine[mid]['total_delay_minutes'] += int(item.get('delay_minutes', 0))
        by_machine[mid]['affected_orders'] += int(item.get('affected_orders', 0))
        by_machine[mid]['affected_tasks'] += int(item.get('affected_tasks', 0))

    machine_ranking = sorted(by_machine.values(), key=lambda x: (-x['count'], -x['affected_orders']))
    return {
        'period': period,
        'total_events': len(logs),
        'total_affected_orders': sum(int(x.get('affected_orders', 0)) for x in logs),
        'total_affected_tasks': sum(int(x.get('affected_tasks', 0)) for x in logs),
        'total_delay_minutes': sum(int(x.get('delay_minutes', 0)) for x in logs),
        'by_type': dict(by_type),
        'machine_ranking': machine_ranking,
        'logs': logs,
    }


def export_exceptions_excel(summary: dict[str, Any]) -> bytes:
    """导出异常汇总与设备改进分析报表 (.xlsx)。"""
    wb = Workbook()
    head_fill = PatternFill('solid', fgColor='172E37')
    head_font = Font(color='FFFFFF', bold=True)

    ws1 = wb.active
    ws1.title = '异常事件明细'
    ws1.append(['异常编号', '发生时间', '异常类型', '关联对象', '关联设备', '延迟/停机(分钟)', '影响后续工单数', '影响工序数', 'OTD变化(%)', '原因说明'])
    for x in summary['logs']:
        ws1.append([
            x['id'], x['occurred_at'], x['type'], x['target'], x.get('machine_id', '-'),
            x.get('delay_minutes', 0), x.get('affected_orders', 0), x.get('affected_tasks', 0),
            x.get('otd_delta', 0), x.get('reason', ''),
        ])

    ws2 = wb.create_sheet('异常设备改进统计')
    ws2.append(['设备编号', '异常次数', '累计延迟/停机(分钟)', '累计影响工单数', '累计影响工序数'])
    for m in summary['machine_ranking']:
        ws2.append([m['machine_id'], m['count'], m['total_delay_minutes'], m['affected_orders'], m['affected_tasks']])

    for ws in wb.worksheets:
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 20

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_dataset_from_customer_files(bom_source: Any, orders_source: Any, source_label: str = '客户历史数据导入') -> dict[str, Any]:
    """解析客户提供的 BOM 列表与订单列表（支持 .xls/.xlsx 路径或 BytesIO），
    自动补齐系统内置的 SOT-23-13R 工艺路线、设备台账、UPH 产能与设备状态。
    """
    import pandas as pd

    try:
        bom_df = pd.read_excel(bom_source)
        ord_df = pd.read_excel(orders_source)
    except ImportError as exc:
        raise ValueError('读取 .xls 老格式文件缺少 xlrd 依赖，请执行 pip install xlrd>=2.0.1，或将文件另存为 .xlsx 后重新上传。') from exc

    # 1. 解析 BOM：建立 产品代码 -> (db_process, wb_process) 映射
    bom_map: dict[str, dict[str, str]] = {}
    for _, row in bom_df.iterrows():
        code = str(row.get('产品代码', '')).strip()
        if not code or code == 'nan':
            continue
        model_name = str(row.get('产品型号', ''))
        die_cnt_raw = row.get('焊片数量', 1)
        try:
            die_cnt = int(float(die_cnt_raw)) if pd.notna(die_cnt_raw) else 1
        except (ValueError, TypeError):
            die_cnt = 1
        db_proc = '双芯工艺' if (die_cnt >= 2 or '双芯' in model_name) else '单芯工艺'

        wire_raw = row.get('焊线线数', 1)
        try:
            wire_num = int(float(wire_raw)) if pd.notna(wire_raw) else 1
        except (ValueError, TypeError):
            wire_num = 1
        wire_num = max(1, min(6, wire_num))
        wb_proc = f'焊线{wire_num}'

        bom_map[code] = {'db_process': db_proc, 'wb_process': wb_proc}

    # 2. 解析订单列表
    orders: list[dict[str, Any]] = []
    min_release: datetime | None = None
    for idx, row in ord_df.iterrows():
        raw_mo = str(row.get('制造单号', '')).replace('\t', '').strip()
        if not raw_mo or raw_mo == 'nan':
            continue
        prod_code = str(row.get('产品代码', '')).strip()
        cust_code = str(row.get('客户代码', '')).strip() or 'CUST'
        pkg = str(row.get('封装形式', '')).strip() or 'SOT-23-13R'
        if pkg not in PACKAGE_ROUTINGS:
            pkg = 'SOT-23-13R'

        qty_k = row.get('产成品数量(K)', 0)
        try:
            qty = max(1000, round(float(qty_k) * 1000))
        except (ValueError, TypeError):
            continue

        order_dt = pd.to_datetime(row.get('下单时间'), errors='coerce')
        rel_dt = pd.to_datetime(row.get('发料时间'), errors='coerce')
        due_dt = pd.to_datetime(row.get('预期交货完成日期'), errors='coerce')

        if pd.isna(rel_dt) and pd.isna(order_dt):
            continue
        if pd.isna(rel_dt):
            rel_dt = order_dt
        elif pd.notna(order_dt) and order_dt > rel_dt:
            rel_dt = order_dt
        rel_py = rel_dt.to_pydatetime().replace(tzinfo=None)

        if pd.isna(due_dt):
            due_py = rel_py + timedelta(days=7)
        else:
            due_py = due_dt.to_pydatetime().replace(tzinfo=None)
            if due_py.hour == 0 and due_py.minute == 0:
                due_py = due_py.replace(hour=23, minute=59)

        if min_release is None or rel_py < min_release:
            min_release = rel_py

        is_rush = (due_py - rel_py) <= timedelta(hours=36)
        priority = 95 if is_rush else 60
        po_val = str(row.get('PO', '')).strip()
        sales_order = po_val if (po_val and po_val != 'nan') else f"SO-{cust_code}-{rel_py.strftime('%y%m')}"

        proc_info = bom_map.get(prod_code, {'db_process': '单芯工艺', 'wb_process': '焊线1'})
        orders.append({
            'sales_order': sales_order,
            'order_code': raw_mo,
            'customer': cust_code,
            'package': pkg,
            'db_process': proc_info['db_process'],
            'wb_process': proc_info['wb_process'],
            'qty': qty,
            'release_time': rel_py.isoformat(timespec='minutes'),
            'due_time': due_py.isoformat(timespec='minutes'),
            'priority': priority,
            'is_rush': is_rush,
        })

    if not orders:
        raise ValueError('未在订单表中解析到有效制造单，请检查表头是否包含「制造单号」「产成品数量(K)」「发料时间」。')

    snapshot = (min_release or datetime(2026, 1, 3, 8, 0)).replace(minute=0, second=0, microsecond=0)
    machines = _build_machines('standard_mix', snapshot)
    return {
        'scenario_id': 'customer_import',
        'scenario_name': source_label,
        'source_type': 'customer_excel',
        'snapshot': snapshot.isoformat(timespec='minutes'),
        'routings': deepcopy(PACKAGE_ROUTINGS),
        'machines': machines,
        'orders': orders,
        'wip': [],
        'exception_logs': [],
        'setup_matrix': [
            {'from': k[0], 'to': k[1], 'minutes': v}
            for k, v in DEFAULT_SETUP_MINUTES.items()
        ],
    }


def compute_execution_deviation(dataset: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """基于本地沙箱模拟 MES 实绩，生成计划与实际执行偏差看板数据。"""
    rng = random.Random(20261212 + len(plan.get('tasks', [])))
    tasks = sorted(plan.get('tasks', []), key=lambda x: x['start_time'])[:18]
    rows = []
    on_time_start = 0
    on_time_end = 0
    over_threshold = 0
    total_abs_dev = 0

    for idx, t in enumerate(tasks):
        p_start = _parse_dt(t['start_time'])
        p_end = _parse_dt(t['end_time'])
        # 模拟部分工序准点、部分因换模/上料/微停产生正负偏差
        if idx % 5 == 1:
            s_dev = rng.choice([25, 35, 45])
            e_dev = s_dev + rng.choice([10, 15, 20])
        elif idx % 4 == 2:
            s_dev = rng.choice([5, 10])
            e_dev = s_dev + rng.choice([5, 10])
        else:
            s_dev = rng.choice([-5, 0, 0, 5])
            e_dev = s_dev + rng.choice([-5, 0, 5])

        a_start = p_start + timedelta(minutes=s_dev)
        a_end = p_end + timedelta(minutes=e_dev)
        if s_dev <= 10:
            on_time_start += 1
        if e_dev <= 10:
            on_time_end += 1
        if e_dev > 30:
            over_threshold += 1
            status = '严重延误预警'
        elif e_dev > 10:
            status = '轻微延迟'
        else:
            status = '正常履约'
        total_abs_dev += abs(e_dev)

        rows.append({
            'task_id': t['task_id'],
            'order_code': t['order_code'],
            'lot_id': t['lot_id'],
            'package': t['package'],
            'station': t['station'],
            'machine': t['machine'],
            'planned_start': t['start_time'],
            'planned_end': t['end_time'],
            'actual_start': a_start.isoformat(timespec='minutes'),
            'actual_end': a_end.isoformat(timespec='minutes'),
            'start_dev_min': s_dev,
            'end_dev_min': e_dev,
            'status': status,
        })

    n = max(1, len(rows))
    return {
        'kpis': {
            'tracked_tasks': len(rows),
            'start_adherence_rate': round(on_time_start / n * 100, 1),
            'finish_adherence_rate': round(on_time_end / n * 100, 1),
            'avg_dev_minutes': round(total_abs_dev / n, 1),
            'over_threshold_count': over_threshold,
        },
        'rows': rows,
    }


def answer_assistant_question(dataset: dict[str, Any], plan: dict[str, Any], question: str) -> dict[str, Any]:
    """无需任何外部 API Key 的本地规则与沙箱试算智能问答引擎。"""
    q = (question or '').strip()
    q_upper = q.upper()
    k = plan['kpis']

    # 1. 查询某台设备实时状态，或试算某台设备停机影响
    mentioned_machine = next((m['id'] for m in dataset['machines'] if m['id'] in q_upper), None)
    if mentioned_machine and any(w in q for w in ('停', '故障', '坏', '维修', '影响')):
        sim_ds = deepcopy(dataset)
        for m in sim_ds['machines']:
            if m['id'] == mentioned_machine:
                m['status'] = '停机'
        sim_plan = run_aps_schedule(sim_ds, strategy=plan['strategy'])
        imp = analyze_impact(plan, sim_plan, f'{mentioned_machine} 停机试算')
        delayed_n = len(imp['delayed_orders'])
        return {
            'answer': (
                f"【沙箱即时试算】若设备 {mentioned_machine} 突发停机：\n"
                f"• 准交率 OTD 将从 {k['otd_rate']}% 变为 {sim_plan['kpis']['otd_rate']}%（变化 {imp['otd_delta']:+.1f}%）\n"
                f"• 共有 {delayed_n} 张制造单交期被推迟，{len(imp['affected_tasks'])} 个后续工序发生机台改派或顺延。\n"
                f"• 建议：可在顶部点击「🔧 机台异常」正式应用或查看详细受影响单据。"
            ),
            'action': {'label': '查看受影响工站瓶颈', 'view': 'dashboard'},
        }

    if mentioned_machine:
        mb = plan.get('machine_board', {}).get(mentioned_machine, {})
        return {
            'answer': (
                f"设备 {mentioned_machine} 当前状态为「{mb.get('display_status', '-')}」：\n"
                f"• 当前在制：{mb.get('current_lot') or '暂无在制'}（进度 {mb.get('progress_pct', 0)}%）\n"
                f"• 下一步排程：{mb.get('next_lot') or '暂无后续任务'}"
            ),
            'action': {'label': '前往设备台账查看', 'view': 'machines'},
        }

    # 2. 逾期与交期原因诊断
    if any(w in q for w in ('逾期', '延误', '交期', '晚', '原因')):
        late = [o for o in plan['order_delivery'] if not o['on_time']]
        if not late:
            return {'answer': '当前排产方案所有制造单均预计按期交付，暂无逾期订单。', 'action': {'label': '查看订单明细', 'view': 'orders'}}
        lines = [f"• {o['order_code']}（{o['package']}）：逾期 +{o['delay_hours']}h，原因：{o['root_cause']}" for o in late[:5]]
        return {
            'answer': f"当前共有 {len(late)} 张制造单预计逾期（总准交率 {k['otd_rate']}%）：\n" + '\n'.join(lines) + "\n\n建议：可尝试在「工艺路线与订单」将关键单设为急单，或调小单批上限并行流转。",
            'action': {'label': '前往订单交期表处理', 'view': 'orders'},
        }

    # 3. 瓶颈与提效建议
    if any(w in q for w in ('瓶颈', '负载', '换型', '优化', '提升', '建议')):
        sim_edd = run_aps_schedule(dataset, 'edd')
        sim_ms = run_aps_schedule(dataset, 'min_setup')
        return {
            'answer': (
                f"【当前瓶颈与策略对比诊断】\n"
                f"• 当前瓶颈工站：{k['bottleneck_station']}（负荷率 {k['bottleneck_util']}%），累计换型 {k['total_setup_hours']}h。\n"
                f"• 若切换「交期优先」：预计准交率 {sim_edd['kpis']['otd_rate']}%，Makespan {sim_edd['kpis']['makespan_hours']}h。\n"
                f"• 若切换「最少换型」：换型耗时可压降至 {sim_ms['kpis']['total_setup_hours']}h（节省 {round(k['total_setup_hours'] - sim_ms['kpis']['total_setup_hours'], 1)}h）。"
            ),
            'action': {'label': '去 What-If 方案对比', 'view': 'compare'},
        }

    # 4. 在制与异常情况
    if any(w in q for w in ('在制', 'WIP', '异常', '故障')):
        exc = compute_exception_summary(dataset, 'week')
        wips = [f"{w['lot_id']}({w['machine']})" for w in dataset.get('wip', [])]
        return {
            'answer': (
                f"• 当前快照在制批次（{len(wips)} 批）：{'、'.join(wips) if wips else '无'}\n"
                f"• 本周累计记录异常 {exc['total_events']} 次，累计影响后续工单 {exc['total_affected_orders']} 单。\n"
                f"• 若在制批次突发延迟，可点击顶部「⏱ 在制延迟」提交延迟分钟数并自动重排。"
            ),
            'action': {'label': '打开异常中心报表', 'view': 'exceptions'},
        }

    return {
        'answer': (
            f"当前方案「{plan.get('plan_name', '')}」概况：准交率 {k['otd_rate']}%，Makespan {k['makespan_hours']}h，瓶颈工站 {k['bottleneck_station']}（{k['bottleneck_util']}%）。\n"
            f"您可以直接问我：\n"
            f"1. “哪些订单会逾期？为什么？”\n"
            f"2. “如果 WB05 停机，会影响多少订单？”\n"
            f"3. “当前瓶颈在哪里？怎么优化换型？”\n"
            f"4. “当前在制和本周异常情况如何？”"
        ),
        'action': None,
    }


def export_dataset_excel(dataset: dict[str, Any]) -> bytes:
    """导出当前沙箱或加载场景的原始输入数据集（便于客户或实施人员核对基础数据）。"""
    wb = Workbook()
    head_fill = PatternFill('solid', fgColor='172E37')
    head_font = Font(color='FFFFFF', bold=True)

    ws1 = wb.active
    ws1.title = '订单与制造单'
    ws1.append(['客户订单号', '制造单号', '客户', '封装工艺', 'DB工艺', 'WB工艺', '计划数量(只)', '发料时间', '承诺交期', '优先级', '是否急单'])
    for o in dataset.get('orders', []):
        ws1.append([
            o.get('sales_order', ''), o['order_code'], o.get('customer', ''), o['package'],
            o.get('db_process', ''), o.get('wb_process', ''), o['qty'],
            o['release_time'], o['due_time'], o['priority'], '是' if o.get('is_rush') else '否',
        ])

    ws2 = wb.create_sheet('设备与UPH配置')
    ws2.append(['设备名', '工站', '设备状态', '支持封装', '工艺键', '是否支持', '理论UPH', '班次实际产能', '班次小时'])
    for m in dataset.get('machines', []):
        for k, cfg in m.get('uph_configs', {}).items():
            ws2.append([
                m['id'], m['station'], m['status'], '、'.join(m.get('qualified_packages', [])),
                k, '支持' if cfg.get('supported', True) else '不支持',
                cfg.get('theoretical_uph', 0), cfg.get('actual_shift_cap', 0), cfg.get('shift_hours', 12),
            ])

    ws3 = wb.create_sheet('工艺路线与拆批')
    ws3.append(['封装规格', '拆批上限(只/批)', '工序序列'])
    for pkg, r in dataset.get('routings', {}).items():
        ws3.append([pkg, r['lot_size'], ' → '.join(r['steps'])])

    ws4 = wb.create_sheet('换型矩阵')
    ws4.append(['上一封装', '下一封装', '换型时间(分钟)'])
    for s in dataset.get('setup_matrix', []):
        ws4.append([s['from'], s['to'], s['minutes']])

    ws5 = wb.create_sheet('在制WIP')
    ws5.append(['在制批次号', '制造单号', '封装工艺', '工站', '设备', '数量', '投产时间', '预计完工时间'])
    for w in dataset.get('wip', []):
        ws5.append([w['lot_id'], w['order_code'], w['package'], w['station'], w['machine'], w['qty'], w['start_time'], w['end_time']])

    for ws in wb.worksheets:
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 18

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_dataset_from_customer_files(bom_source: Any, orders_source: Any, source_label: str = '客户历史数据导入') -> dict[str, Any]:
    """解析客户提供的 BOM 列表与订单列表（支持 .xls/.xlsx 路径或 BytesIO），
    自动补齐系统内置的 SOT-23-13R 工艺路线、设备台账、UPH 产能与设备状态。
    """
    import pandas as pd

    try:
        bom_df = pd.read_excel(bom_source)
        ord_df = pd.read_excel(orders_source)
    except ImportError as exc:
        raise ValueError('读取 .xls 老格式文件缺少 xlrd 依赖，请执行 pip install xlrd>=2.0.1，或将文件另存为 .xlsx 后重新上传。') from exc

    # 1. 解析 BOM：建立 产品代码 -> (db_process, wb_process) 映射
    bom_map: dict[str, dict[str, str]] = {}
    for _, row in bom_df.iterrows():
        code = str(row.get('产品代码', '')).strip()
        if not code or code == 'nan':
            continue
        model_name = str(row.get('产品型号', ''))
        die_cnt_raw = row.get('焊片数量', 1)
        try:
            die_cnt = int(float(die_cnt_raw)) if pd.notna(die_cnt_raw) else 1
        except (ValueError, TypeError):
            die_cnt = 1
        db_proc = '双芯工艺' if (die_cnt >= 2 or '双芯' in model_name) else '单芯工艺'

        wire_raw = row.get('焊线线数', 1)
        try:
            wire_num = int(float(wire_raw)) if pd.notna(wire_raw) else 1
        except (ValueError, TypeError):
            wire_num = 1
        wire_num = max(1, min(6, wire_num))
        wb_proc = f'焊线{wire_num}'

        bom_map[code] = {'db_process': db_proc, 'wb_process': wb_proc}

    # 2. 解析订单列表
    orders: list[dict[str, Any]] = []
    min_release: datetime | None = None
    for idx, row in ord_df.iterrows():
        raw_mo = str(row.get('制造单号', '')).replace('\t', '').strip()
        if not raw_mo or raw_mo == 'nan':
            continue
        prod_code = str(row.get('产品代码', '')).strip()
        cust_code = str(row.get('客户代码', '')).strip() or 'CUST'
        pkg = str(row.get('封装形式', '')).strip() or 'SOT-23-13R'
        if pkg not in PACKAGE_ROUTINGS:
            pkg = 'SOT-23-13R'

        qty_k = row.get('产成品数量(K)', 0)
        try:
            qty = max(1000, round(float(qty_k) * 1000))
        except (ValueError, TypeError):
            continue

        order_dt = pd.to_datetime(row.get('下单时间'), errors='coerce')
        rel_dt = pd.to_datetime(row.get('发料时间'), errors='coerce')
        due_dt = pd.to_datetime(row.get('预期交货完成日期'), errors='coerce')

        if pd.isna(rel_dt) and pd.isna(order_dt):
            continue
        if pd.isna(rel_dt):
            rel_dt = order_dt
        elif pd.notna(order_dt) and order_dt > rel_dt:
            rel_dt = order_dt
        rel_py = rel_dt.to_pydatetime().replace(tzinfo=None)

        if pd.isna(due_dt):
            due_py = rel_py + timedelta(days=7)
        else:
            due_py = due_dt.to_pydatetime().replace(tzinfo=None)
            if due_py.hour == 0 and due_py.minute == 0:
                due_py = due_py.replace(hour=23, minute=59)

        if min_release is None or rel_py < min_release:
            min_release = rel_py

        is_rush = (due_py - rel_py) <= timedelta(hours=36)
        priority = 95 if is_rush else 60
        po_val = str(row.get('PO', '')).strip()
        sales_order = po_val if (po_val and po_val != 'nan') else f"SO-{cust_code}-{rel_py.strftime('%y%m')}"

        proc_info = bom_map.get(prod_code, {'db_process': '单芯工艺', 'wb_process': '焊线1'})
        orders.append({
            'sales_order': sales_order,
            'order_code': raw_mo,
            'customer': cust_code,
            'package': pkg,
            'db_process': proc_info['db_process'],
            'wb_process': proc_info['wb_process'],
            'qty': qty,
            'release_time': rel_py.isoformat(timespec='minutes'),
            'due_time': due_py.isoformat(timespec='minutes'),
            'priority': priority,
            'is_rush': is_rush,
        })

    if not orders:
        raise ValueError('未在订单表中解析到有效制造单，请检查表头是否包含「制造单号」「产成品数量(K)」「发料时间」。')

    snapshot = (min_release or datetime(2026, 1, 3, 8, 0)).replace(minute=0, second=0, microsecond=0)
    machines = _build_machines('standard_mix', snapshot)
    return {
        'scenario_id': 'customer_import',
        'scenario_name': source_label,
        'source_type': 'customer_excel',
        'snapshot': snapshot.isoformat(timespec='minutes'),
        'routings': deepcopy(PACKAGE_ROUTINGS),
        'machines': machines,
        'orders': orders,
        'wip': [],
        'exception_logs': [],
        'setup_matrix': [
            {'from': k[0], 'to': k[1], 'minutes': v}
            for k, v in DEFAULT_SETUP_MINUTES.items()
        ],
    }


def compute_exception_summary(dataset: dict[str, Any], period: str = 'month') -> dict[str, Any]:
    """统计本周或本月的异常汇总、受影响工单数及高频异常设备排行。"""
    snap = _parse_dt(dataset['snapshot'])
    days_limit = 7 if period == 'week' else 30
    cutoff = snap - timedelta(days=days_limit)
    all_logs = dataset.get('exception_logs', [])
    logs = [x for x in all_logs if _parse_dt(x['occurred_at']) >= cutoff]
    logs.sort(key=lambda x: x['occurred_at'], reverse=True)

    by_machine: dict[str, dict[str, Any]] = {}
    by_type: dict[str, int] = defaultdict(int)
    for item in logs:
        by_type[item['type']] += 1
        mid = item.get('machine_id') or '-'
        if mid not in by_machine:
            by_machine[mid] = {
                'machine_id': mid,
                'count': 0,
                'total_delay_minutes': 0,
                'affected_orders': 0,
                'affected_tasks': 0,
            }
        by_machine[mid]['count'] += 1
        by_machine[mid]['total_delay_minutes'] += int(item.get('delay_minutes', 0))
        by_machine[mid]['affected_orders'] += int(item.get('affected_orders', 0))
        by_machine[mid]['affected_tasks'] += int(item.get('affected_tasks', 0))

    machine_ranking = sorted(by_machine.values(), key=lambda x: (-x['count'], -x['affected_orders']))
    return {
        'period': period,
        'total_events': len(logs),
        'total_affected_orders': sum(int(x.get('affected_orders', 0)) for x in logs),
        'total_affected_tasks': sum(int(x.get('affected_tasks', 0)) for x in logs),
        'total_delay_minutes': sum(int(x.get('delay_minutes', 0)) for x in logs),
        'by_type': dict(by_type),
        'machine_ranking': machine_ranking,
        'logs': logs,
    }


def export_exceptions_excel(summary: dict[str, Any]) -> bytes:
    """导出异常汇总与设备改进分析报表 (.xlsx)。"""
    wb = Workbook()
    head_fill = PatternFill('solid', fgColor='172E37')
    head_font = Font(color='FFFFFF', bold=True)

    ws1 = wb.active
    ws1.title = '异常事件明细'
    ws1.append(['异常编号', '发生时间', '异常类型', '关联对象', '关联设备', '延迟/停机(分钟)', '影响后续工单数', '影响工序数', 'OTD变化(%)', '原因说明'])
    for x in summary['logs']:
        ws1.append([
            x['id'], x['occurred_at'], x['type'], x['target'], x.get('machine_id', '-'),
            x.get('delay_minutes', 0), x.get('affected_orders', 0), x.get('affected_tasks', 0),
            x.get('otd_delta', 0), x.get('reason', ''),
        ])

    ws2 = wb.create_sheet('异常设备改进统计')
    ws2.append(['设备编号', '异常次数', '累计延迟/停机(分钟)', '累计影响工单数', '累计影响工序数'])
    for m in summary['machine_ranking']:
        ws2.append([m['machine_id'], m['count'], m['total_delay_minutes'], m['affected_orders'], m['affected_tasks']])

    for ws in wb.worksheets:
        ws.freeze_panes = 'A2'
        ws.auto_filter.ref = ws.dimensions
        for cell in ws[1]:
            cell.fill = head_fill
            cell.font = head_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = 20

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_dataset_from_customer_files(bom_source: Any, orders_source: Any, source_label: str = '客户历史数据导入') -> dict[str, Any]:
    """解析客户提供的 BOM 列表与订单列表（支持 .xls/.xlsx 路径或 BytesIO），
    自动补齐系统内置的 SOT-23-13R 工艺路线、设备台账、UPH 产能与设备状态。
    """
    import pandas as pd

    try:
        bom_df = pd.read_excel(bom_source)
        ord_df = pd.read_excel(orders_source)
    except ImportError as exc:
        raise ValueError('读取 .xls 老格式文件缺少 xlrd 依赖，请执行 pip install xlrd>=2.0.1，或将文件另存为 .xlsx 后重新上传。') from exc

    # 1. 解析 BOM：建立 产品代码 -> (db_process, wb_process) 映射
    bom_map: dict[str, dict[str, str]] = {}
    for _, row in bom_df.iterrows():
        code = str(row.get('产品代码', '')).strip()
        if not code or code == 'nan':
            continue
        model_name = str(row.get('产品型号', ''))
        die_cnt_raw = row.get('焊片数量', 1)
        try:
            die_cnt = int(float(die_cnt_raw)) if pd.notna(die_cnt_raw) else 1
        except (ValueError, TypeError):
            die_cnt = 1
        db_proc = '双芯工艺' if (die_cnt >= 2 or '双芯' in model_name) else '单芯工艺'

        wire_raw = row.get('焊线线数', 1)
        try:
            wire_num = int(float(wire_raw)) if pd.notna(wire_raw) else 1
        except (ValueError, TypeError):
            wire_num = 1
        wire_num = max(1, min(6, wire_num))
        wb_proc = f'焊线{wire_num}'

        bom_map[code] = {'db_process': db_proc, 'wb_process': wb_proc}

    # 2. 解析订单列表
    orders: list[dict[str, Any]] = []
    min_release: datetime | None = None
    for idx, row in ord_df.iterrows():
        raw_mo = str(row.get('制造单号', '')).replace('\t', '').strip()
        if not raw_mo or raw_mo == 'nan':
            continue
        prod_code = str(row.get('产品代码', '')).strip()
        cust_code = str(row.get('客户代码', '')).strip() or 'CUST'
        pkg = str(row.get('封装形式', '')).strip() or 'SOT-23-13R'
        if pkg not in PACKAGE_ROUTINGS:
            pkg = 'SOT-23-13R'

        qty_k = row.get('产成品数量(K)', 0)
        try:
            qty = max(1000, round(float(qty_k) * 1000))
        except (ValueError, TypeError):
            continue

        order_dt = pd.to_datetime(row.get('下单时间'), errors='coerce')
        rel_dt = pd.to_datetime(row.get('发料时间'), errors='coerce')
        due_dt = pd.to_datetime(row.get('预期交货完成日期'), errors='coerce')

        if pd.isna(rel_dt) and pd.isna(order_dt):
            continue
        if pd.isna(rel_dt):
            rel_dt = order_dt
        elif pd.notna(order_dt) and order_dt > rel_dt:
            rel_dt = order_dt
        rel_py = rel_dt.to_pydatetime().replace(tzinfo=None)

        if pd.isna(due_dt):
            due_py = rel_py + timedelta(days=7)
        else:
            due_py = due_dt.to_pydatetime().replace(tzinfo=None)
            if due_py.hour == 0 and due_py.minute == 0:
                due_py = due_py.replace(hour=23, minute=59)

        if min_release is None or rel_py < min_release:
            min_release = rel_py

        is_rush = (due_py - rel_py) <= timedelta(hours=36)
        priority = 95 if is_rush else 60
        po_val = str(row.get('PO', '')).strip()
        sales_order = po_val if (po_val and po_val != 'nan') else f"SO-{cust_code}-{rel_py.strftime('%y%m')}"

        proc_info = bom_map.get(prod_code, {'db_process': '单芯工艺', 'wb_process': '焊线1'})
        orders.append({
            'sales_order': sales_order,
            'order_code': raw_mo,
            'customer': cust_code,
            'package': pkg,
            'db_process': proc_info['db_process'],
            'wb_process': proc_info['wb_process'],
            'qty': qty,
            'release_time': rel_py.isoformat(timespec='minutes'),
            'due_time': due_py.isoformat(timespec='minutes'),
            'priority': priority,
            'is_rush': is_rush,
        })

    if not orders:
        raise ValueError('未在订单表中解析到有效制造单，请检查表头是否包含「制造单号」「产成品数量(K)」「发料时间」。')

    snapshot = (min_release or datetime(2026, 1, 3, 8, 0)).replace(minute=0, second=0, microsecond=0)
    machines = _build_machines('standard_mix', snapshot)
    return {
        'scenario_id': 'customer_import',
        'scenario_name': source_label,
        'source_type': 'customer_excel',
        'snapshot': snapshot.isoformat(timespec='minutes'),
        'routings': deepcopy(PACKAGE_ROUTINGS),
        'machines': machines,
        'orders': orders,
        'wip': [],
        'exception_logs': [],
        'setup_matrix': [
            {'from': k[0], 'to': k[1], 'minutes': v}
            for k, v in DEFAULT_SETUP_MINUTES.items()
        ],
    }


def compute_execution_deviation(dataset: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
    """基于本地沙箱模拟 MES 实绩，生成计划与实际执行偏差看板数据。"""
    rng = random.Random(20261212 + len(plan.get('tasks', [])))
    tasks = sorted(plan.get('tasks', []), key=lambda x: x['start_time'])[:18]
    rows = []
    on_time_start = 0
    on_time_end = 0
    over_threshold = 0
    total_abs_dev = 0

    for idx, t in enumerate(tasks):
        p_start = _parse_dt(t['start_time'])
        p_end = _parse_dt(t['end_time'])
        # 模拟部分工序准点、部分因换模/上料/微停产生正负偏差
        if idx % 5 == 1:
            s_dev = rng.choice([25, 35, 45])
            e_dev = s_dev + rng.choice([10, 15, 20])
        elif idx % 4 == 2:
            s_dev = rng.choice([5, 10])
            e_dev = s_dev + rng.choice([5, 10])
        else:
            s_dev = rng.choice([-5, 0, 0, 5])
            e_dev = s_dev + rng.choice([-5, 0, 5])

        a_start = p_start + timedelta(minutes=s_dev)
        a_end = p_end + timedelta(minutes=e_dev)
        if s_dev <= 10:
            on_time_start += 1
        if e_dev <= 10:
            on_time_end += 1
        if e_dev > 30:
            over_threshold += 1
            status = '严重延误预警'
        elif e_dev > 10:
            status = '轻微延迟'
        else:
            status = '正常履约'
        total_abs_dev += abs(e_dev)

        rows.append({
            'task_id': t['task_id'],
            'order_code': t['order_code'],
            'lot_id': t['lot_id'],
            'package': t['package'],
            'station': t['station'],
            'machine': t['machine'],
            'planned_start': t['start_time'],
            'planned_end': t['end_time'],
            'actual_start': a_start.isoformat(timespec='minutes'),
            'actual_end': a_end.isoformat(timespec='minutes'),
            'start_dev_min': s_dev,
            'end_dev_min': e_dev,
            'status': status,
        })

    n = max(1, len(rows))
    return {
        'kpis': {
            'tracked_tasks': len(rows),
            'start_adherence_rate': round(on_time_start / n * 100, 1),
            'finish_adherence_rate': round(on_time_end / n * 100, 1),
            'avg_dev_minutes': round(total_abs_dev / n, 1),
            'over_threshold_count': over_threshold,
        },
        'rows': rows,
    }


def answer_assistant_question(dataset: dict[str, Any], plan: dict[str, Any], question: str) -> dict[str, Any]:
    """无需任何外部 API Key 的本地规则与沙箱试算智能问答引擎。"""
    q = (question or '').strip()
    q_upper = q.upper()
    k = plan['kpis']

    # 1. 查询某台设备实时状态，或试算某台设备停机影响
    mentioned_machine = next((m['id'] for m in dataset['machines'] if m['id'] in q_upper), None)
    if mentioned_machine and any(w in q for w in ('停', '故障', '坏', '维修', '影响')):
        sim_ds = deepcopy(dataset)
        for m in sim_ds['machines']:
            if m['id'] == mentioned_machine:
                m['status'] = '停机'
        sim_plan = run_aps_schedule(sim_ds, strategy=plan['strategy'])
        imp = analyze_impact(plan, sim_plan, f'{mentioned_machine} 停机试算')
        delayed_n = len(imp['delayed_orders'])
        return {
            'answer': (
                f"【沙箱即时试算】若设备 {mentioned_machine} 突发停机：\n"
                f"• 准交率 OTD 将从 {k['otd_rate']}% 变为 {sim_plan['kpis']['otd_rate']}%（变化 {imp['otd_delta']:+.1f}%）\n"
                f"• 共有 {delayed_n} 张制造单交期被推迟，{len(imp['affected_tasks'])} 个后续工序发生机台改派或顺延。\n"
                f"• 建议：可在顶部点击「🔧 机台异常」正式应用或查看详细受影响单据。"
            ),
            'action': {'label': '查看受影响工站瓶颈', 'view': 'dashboard'},
        }

    if mentioned_machine:
        mb = plan.get('machine_board', {}).get(mentioned_machine, {})
        return {
            'answer': (
                f"设备 {mentioned_machine} 当前状态为「{mb.get('display_status', '-')}」：\n"
                f"• 当前在制：{mb.get('current_lot') or '暂无在制'}（进度 {mb.get('progress_pct', 0)}%）\n"
                f"• 下一步排程：{mb.get('next_lot') or '暂无后续任务'}"
            ),
            'action': {'label': '前往设备台账查看', 'view': 'machines'},
        }

    # 2. 逾期与交期原因诊断
    if any(w in q for w in ('逾期', '延误', '交期', '晚', '原因')):
        late = [o for o in plan['order_delivery'] if not o['on_time']]
        if not late:
            return {'answer': '当前排产方案所有制造单均预计按期交付，暂无逾期订单。', 'action': {'label': '查看订单明细', 'view': 'orders'}}
        lines = [f"• {o['order_code']}（{o['package']}）：逾期 +{o['delay_hours']}h，原因：{o['root_cause']}" for o in late[:5]]
        return {
            'answer': f"当前共有 {len(late)} 张制造单预计逾期（总准交率 {k['otd_rate']}%）：\n" + '\n'.join(lines) + "\n\n建议：可尝试在「工艺路线与订单」将关键单设为急单，或调小单批上限并行流转。",
            'action': {'label': '前往订单交期表处理', 'view': 'orders'},
        }

    # 3. 瓶颈与提效建议
    if any(w in q for w in ('瓶颈', '负载', '换型', '优化', '提升', '建议')):
        sim_edd = run_aps_schedule(dataset, 'edd')
        sim_ms = run_aps_schedule(dataset, 'min_setup')
        return {
            'answer': (
                f"【当前瓶颈与策略对比诊断】\n"
                f"• 当前瓶颈工站：{k['bottleneck_station']}（负荷率 {k['bottleneck_util']}%），累计换型 {k['total_setup_hours']}h。\n"
                f"• 若切换「交期优先」：预计准交率 {sim_edd['kpis']['otd_rate']}%，Makespan {sim_edd['kpis']['makespan_hours']}h。\n"
                f"• 若切换「最少换型」：换型耗时可压降至 {sim_ms['kpis']['total_setup_hours']}h（节省 {round(k['total_setup_hours'] - sim_ms['kpis']['total_setup_hours'], 1)}h）。"
            ),
            'action': {'label': '去 What-If 方案对比', 'view': 'compare'},
        }

    # 4. 在制与异常情况
    if any(w in q for w in ('在制', 'WIP', '异常', '故障')):
        exc = compute_exception_summary(dataset, 'week')
        wips = [f"{w['lot_id']}({w['machine']})" for w in dataset.get('wip', [])]
        return {
            'answer': (
                f"• 当前快照在制批次（{len(wips)} 批）：{'、'.join(wips) if wips else '无'}\n"
                f"• 本周累计记录异常 {exc['total_events']} 次，累计影响后续工单 {exc['total_affected_orders']} 单。\n"
                f"• 若在制批次突发延迟，可点击顶部「⏱ 在制延迟」提交延迟分钟数并自动重排。"
            ),
            'action': {'label': '打开异常中心报表', 'view': 'exceptions'},
        }

    return {
        'answer': (
            f"当前方案「{plan.get('plan_name', '')}」概况：准交率 {k['otd_rate']}%，Makespan {k['makespan_hours']}h，瓶颈工站 {k['bottleneck_station']}（{k['bottleneck_util']}%）。\n"
            f"您可以直接问我：\n"
            f"1. “哪些订单会逾期？为什么？”\n"
            f"2. “如果 WB05 停机，会影响多少订单？”\n"
            f"3. “当前瓶颈在哪里？怎么优化换型？”\n"
            f"4. “当前在制和本周异常情况如何？”"
        ),
        'action': None,
    }