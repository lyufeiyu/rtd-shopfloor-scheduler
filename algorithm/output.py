"""将单工站排程导出为甘特图和 Excel 工作簿。"""

import math
import os

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
import pandas as pd
from openpyxl.utils import get_column_letter


plt.rcParams['font.sans-serif'] = ['SimHei']
plt.rcParams['axes.unicode_minus'] = False

SCHEDULE_EXPORT_COLUMNS = [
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

UNSCHEDULED_EXPORT_COLUMNS = [
    'job_id',
    '制造单号',
    '批次',
    '工艺路线',
    '下一工站',
    '数量',
]

WIP_COLUMN_NAMES = {
    'machine': '设备',
    'route': '工艺路线',
    'quantity': '数量',
    'start_time': '投产时间',
    'finish_time': '预计完成时间',
}

TIME_COLUMNS = ['开始时间', '完成时间', '投产时间', '预计完成时间']


def _used_machines(schedule, initial_wip):
    """返回甘特图中真正存在 WIP 或新任务的设备。"""
    machines = set()
    if not initial_wip.empty:
        machines.update(initial_wip['machine'].tolist())
    if not schedule.empty:
        machines.update(schedule['设备'].tolist())
    return sorted(machines)


WIP_COLOR = '#8ecae6'
PRIORITY_CMAP = 'YlOrRd'


def _priority_color_map(schedule):
    """为当前工站的优先级建立稳定颜色映射。"""
    if schedule.empty or '优先级' not in schedule.columns:
        return {}, None

    priorities = sorted(
        {float(value) for value in schedule['优先级'].dropna()}
    )
    if not priorities:
        return {}, None

    colormap = plt.get_cmap(PRIORITY_CMAP)
    if len(priorities) == 1:
        positions = {priorities[0]: 0.72}
    else:
        positions = {
            priority: 0.25 + 0.70 * index / (len(priorities) - 1)
            for index, priority in enumerate(priorities)
        }
    return {
        priority: colormap(position)
        for priority, position in positions.items()
    }, priorities


def _short_job_code(number):
    """生成紧凑且稳定的任务编号，例如 a1、a2、...、b1。"""
    first_symbols = 'abcdefghijklmnopqrstuvwxyz'
    second_symbols = '123456789abcdefghijklmnopqrstuvwxyz0'
    number -= 1
    return (
        first_symbols[number // len(second_symbols)]
        + second_symbols[number % len(second_symbols)]
    )


def _add_job_codes(schedule):
    """为每个已排任务增加图内短编号，并返回底部对照表数据。"""
    schedule = schedule.copy()
    if schedule.empty:
        schedule['_gantt_code'] = pd.Series(dtype='object')
        return schedule, []

    mappings = []
    codes = []
    for number, (_, row) in enumerate(schedule.iterrows(), start=1):
        code = _short_job_code(number)
        codes.append(code)
        mappings.append(
            {
                'code': code,
                'job_id': str(row['job_id']),
                'start': pd.Timestamp(row['开始时间']),
                'finish': pd.Timestamp(row['完成时间']),
            }
        )
    schedule['_gantt_code'] = codes
    return schedule, mappings


def _draw_initial_wip(
    axis,
    initial_wip,
    y_position,
    current_time,
    window_start=None,
    window_end=None,
):
    """绘制 WIP；使用浅蓝斜线，与新排任务明确区分。"""
    if initial_wip.empty:
        return

    for _, row in initial_wip.iterrows():
        machine = row['machine']
        if machine not in y_position:
            continue

        start = max(pd.Timestamp(row['start_time']), current_time)
        finish = pd.Timestamp(row['finish_time'])
        if window_start is not None:
            start = max(start, window_start)
        if window_end is not None:
            finish = min(finish, window_end)
        if finish <= current_time:
            continue
        if finish <= start:
            continue

        axis.barh(
            y_position[machine],
            finish - start,
            left=start,
            height=0.62,
            color=WIP_COLOR,
            edgecolor='#2f6690',
            linewidth=0.8,
            alpha=0.75,
            hatch='//',
        )


def _draw_new_jobs(
    axis,
    schedule,
    y_position,
    priority_colors,
    window_start=None,
    window_end=None,
    show_labels=False,
):
    """绘制新排任务，并只给有足够空间的长任务加标签。"""
    if schedule.empty:
        return

    visible_rows = []
    for _, row in schedule.iterrows():
        machine = row['设备']
        if machine not in y_position:
            continue

        original_start = pd.Timestamp(row['开始时间'])
        original_finish = pd.Timestamp(row['完成时间'])
        start = original_start
        finish = original_finish
        if window_start is not None:
            start = max(start, window_start)
        if window_end is not None:
            finish = min(finish, window_end)
        if finish <= start:
            continue

        priority = float(row.get('优先级', 0))
        axis.barh(
            y_position[machine],
            finish - start,
            left=start,
            height=0.62,
            color=priority_colors.get(priority, '#7f8c8d'),
            edgecolor='white',
            linewidth=0.45,
            alpha=0.95,
        )
        visible_rows.append((row, start, finish, original_start, original_finish))

    if not show_labels or not visible_rows:
        return

    # 条块内使用短编号而不是完整 job_id。短编号与图下方对照表一一对应，
    # 因此即使极短任务无法容纳文字，也不会失去任务身份。
    axis.figure.canvas.draw()
    axis_width_pixels = max(axis.bbox.width, 1)
    x_start, x_end = axis.get_xlim()
    span_minutes = (mdates.num2date(x_end) - mdates.num2date(x_start)).total_seconds() / 60
    minutes_per_pixel = span_minutes / axis_width_pixels
    last_label_end = {}
    for row, start, finish, original_start, original_finish in visible_rows:
        label = str(row.get('_gantt_code', row['job_id']))
        label_width_minutes = len(label) * 4.4 * minutes_per_pixel
        visible_minutes = (finish - start).total_seconds() / 60
        if visible_minutes < label_width_minutes + 8:
            continue

        machine = row['设备']
        if start < last_label_end.get(machine, pd.Timestamp.min):
            continue

        middle = start + (finish - start) / 2
        axis.text(
            middle,
            y_position[machine],
            label,
            ha='center',
            va='center',
            fontsize=6.5,
            color='#222222',
            clip_on=True,
        )
        last_label_end[machine] = finish + pd.Timedelta(minutes=5)


def _finish_times(schedule, initial_wip):
    """收集甘特图上所有区间的完成时间，用于自动确定 X 轴范围。"""
    values = []
    if not initial_wip.empty:
        values.extend(pd.to_datetime(initial_wip['finish_time']).tolist())
    if not schedule.empty:
        values.extend(pd.to_datetime(schedule['完成时间']).tolist())
    return values


def _used_time_bounds(schedule, initial_wip, current_time):
    """返回甘特图的真实时间范围，至少包含快照时间。"""
    finish_times = _finish_times(schedule, initial_wip)
    if not finish_times:
        return current_time, current_time + pd.Timedelta(hours=1)
    return current_time, max(finish_times)


def _time_windows(start, finish):
    """长时间跨度时切成多个详情窗，避免数百个任务挤成一条彩带。"""
    span_days = max((finish - start).total_seconds() / 86400, 1 / 24)
    if span_days <= 7:
        return [(start, finish)]

    window_days = max(1, math.ceil(span_days / 8))
    windows = []
    window_start = start
    step = pd.Timedelta(days=window_days)
    while window_start < finish:
        window_end = min(window_start + step, finish)
        windows.append((window_start, window_end))
        window_start = window_end
    return windows


def _configure_gantt_axes(
    axis,
    used_machines,
    schedule,
    initial_wip,
    current_time,
    x_start=None,
    x_end=None,
    title=None,
    show_start_line=True,
    show_y_labels=True,
    show_legend=False,
    y_label_fontsize=8,
    y_axis_label=None,
):
    """设置甘特图坐标、时间范围、网格和参考线。"""
    if show_start_line and x_start is not None and x_start <= current_time <= (x_end or current_time):
        axis.axvline(
            current_time,
            color='#264653',
            linestyle='--',
            linewidth=1.2,
            label='排产开始时间',
        )
    axis.set_yticks(range(len(used_machines)))
    axis.set_yticklabels(
        used_machines if show_y_labels else [],
        fontsize=y_label_fontsize,
    )
    axis.tick_params(axis='y', pad=3)
    axis.invert_yaxis()

    locator = mdates.AutoDateLocator(minticks=4, maxticks=8)
    axis.xaxis.set_major_locator(locator)
    axis.xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator))

    if x_start is not None and x_end is not None:
        padding = min(pd.Timedelta(minutes=30), max(x_end - x_start, pd.Timedelta(minutes=1)) * 0.015)
        axis.set_xlim(x_start - padding, x_end + padding)

    axis.set_xlabel('时间')
    axis.set_ylabel(
        y_axis_label if y_axis_label is not None else ('设备' if show_y_labels else '')
    )
    if title:
        axis.set_title(title, loc='left', fontsize=10, pad=11)
    axis.grid(axis='x', linestyle='-', color='#d9e2ec', alpha=0.8)
    axis.grid(axis='y', linestyle='-', color='#edf2f7', alpha=0.9)
    axis.set_axisbelow(True)
    if show_legend:
        axis.legend(loc='upper right', frameon=True, framealpha=0.92, fontsize=8)


def _gantt_legend(axis, priority_colors, priorities):
    """添加含义明确的 WIP/优先级图例。"""
    handles = [
        Patch(
            facecolor=WIP_COLOR,
            edgecolor='#2f6690',
            hatch='//',
            alpha=0.75,
            label='初始 WIP',
        )
    ]
    handles.extend(
        Patch(
            facecolor=priority_colors[priority],
            edgecolor='white',
            label=f'优先级 {priority:g}',
        )
        for priority in priorities
    )
    axis.legend(
        handles=handles,
        loc='upper right',
        ncol=min(len(handles), 6),
        frameon=True,
        framealpha=0.94,
        fontsize=8,
    )


def _draw_job_mapping(figure, mappings, figure_height, mapping_height):
    """在图底部绘制短编号到完整 job_ID 的对照表。"""
    column_count = 4
    rows_per_column = max(1, math.ceil(len(mappings) / column_count))
    line_height = 0.15
    top_y = (mapping_height - 0.25) / figure_height
    figure.text(
        0.07,
        top_y,
        '任务编号对照：图中短编号 → 完整 job_ID（后附开始时间，便于定位极短任务）',
        fontsize=8,
        fontweight='bold',
        color='#243b53',
    )

    for index, mapping in enumerate(mappings):
        column = index // rows_per_column
        row = index % rows_per_column
        x = 0.07 + column * 0.23
        y = (
            mapping_height
            - 0.48
            - row * line_height
        ) / figure_height
        text = (
            f"{mapping['code']} = {mapping['job_id']}"
            f" | {mapping['start']:%m-%d %H:%M}"
        )
        figure.text(
            x,
            y,
            text,
            fontsize=6.2,
            family='monospace',
            color='#52606d',
            va='top',
        )


def _large_machine_groups(schedule, initial_wip, machines, group_size=15):
    """按关注度排序后把大工站设备拆成可读的设备组。"""
    scheduled_count = (
        schedule['设备'].value_counts().to_dict()
        if not schedule.empty
        else {}
    )
    wip_count = (
        initial_wip['machine'].value_counts().to_dict()
        if not initial_wip.empty
        else {}
    )
    ordered = sorted(
        machines,
        key=lambda machine: (
            -scheduled_count.get(machine, 0),
            -wip_count.get(machine, 0),
            machine,
        ),
    )
    return [ordered[index:index + group_size] for index in range(0, len(ordered), group_size)]


def plot_gantt(result, current_time, save_path=None, show=False):
    """绘制可读的单工站甘特图，可保存到文件或显示窗口。

    时间跨度较长时，图中保留一个总览轴，并把详情拆成多个时间窗口；这样既能
    看全局负荷，又不会让密集任务和标签挤成一条彩带。
    """
    schedule, job_mappings = _add_job_codes(result['schedule'])
    initial_wip = result['initial_wip']
    snapshot = pd.Timestamp(current_time)
    machines = _used_machines(schedule, initial_wip)

    if not machines:
        print('没有可绘制的排产结果')
        return

    y_position = {machine: index for index, machine in enumerate(machines)}
    priority_colors, priorities = _priority_color_map(schedule)
    x_start, x_end = _used_time_bounds(schedule, initial_wip, snapshot)
    windows = _time_windows(x_start, x_end)
    station = ''
    if not schedule.empty and '工站' in schedule.columns:
        station = str(schedule.iloc[0]['工站'])
    station_title = f'{station} 工站排产甘特图' if station else '单工站排产甘特图'

    machine_count = len(machines)
    if machine_count > 30:
        groups = _large_machine_groups(schedule, initial_wip, machines)
        row_height = 0.50
        detail_height = max(
            1.8,
            row_height * max(len(group) for group in groups) + 0.85,
        )
        mapping_rows = max(1, math.ceil(len(job_mappings) / 4))
        mapping_height = max(1.25, 0.65 + mapping_rows * 0.16)
        panel_count = len(groups) * len(windows)
        figure_height = 2.35 + detail_height * panel_count + mapping_height
        figure, axes = plt.subplots(
            nrows=panel_count,
            ncols=1,
            figsize=(20, figure_height),
            gridspec_kw={'height_ratios': [detail_height] * panel_count},
            squeeze=False,
        )
        axes = axes.ravel()

        panel_index = 0
        for window_start, window_end in windows:
            for group_index, group in enumerate(groups, start=1):
                axis = axes[panel_index]
                panel_index += 1
                y_position = {
                    machine: index
                    for index, machine in enumerate(group)
                }
                visible = (
                    schedule[schedule['设备'].isin(group)]
                    if not schedule.empty
                    else schedule
                )
                visible_count = int(
                    (
                        (pd.to_datetime(visible['开始时间']) < window_end)
                        & (pd.to_datetime(visible['完成时间']) > window_start)
                    ).sum()
                ) if not visible.empty else 0
                title = (
                    f'设备组 {group_index}/{len(groups)} · '
                    f'{len(group)} 台设备 · '
                    f'{window_start:%m-%d %H:%M} — {window_end:%m-%d %H:%M} · '
                    f'{visible_count} 个任务'
                )
                _configure_gantt_axes(
                    axis,
                    group,
                    schedule,
                    initial_wip,
                    snapshot,
                    x_start=window_start,
                    x_end=window_end,
                    title=title,
                    show_start_line=window_start <= snapshot <= window_end,
                    show_y_labels=True,
                    y_label_fontsize=7,
                )
                _draw_initial_wip(
                    axis,
                    initial_wip,
                    y_position,
                    snapshot,
                    window_start=window_start,
                    window_end=window_end,
                )
                _draw_new_jobs(
                    axis,
                    schedule,
                    y_position,
                    priority_colors,
                    window_start=window_start,
                    window_end=window_end,
                    show_labels=True,
                )
                if panel_index == 1:
                    _gantt_legend(axis, priority_colors, priorities or [])

        figure.suptitle(
            station_title,
            fontsize=15,
            fontweight='bold',
            y=0.985,
        )
        figure.text(
            0.5,
            0.955,
            (
                f'设备较多，已按每组最多 15 台拆分 · '
                f'排产时间范围 {x_start:%Y-%m-%d %H:%M} — {x_end:%Y-%m-%d %H:%M}'
                f' · {machine_count} 台设备 · 已排 {len(schedule)} 个任务'
            ),
            ha='center',
            fontsize=9,
            color='#52606d',
        )
        figure.text(
            0.01,
            0.003,
            '说明：颜色表示优先级；斜线表示初始 WIP；设备按组分面显示，详情条块使用短编号，完整 job_ID 对照表位于图下方。',
            fontsize=8,
            color='#52606d',
        )
        figure.subplots_adjust(
            top=0.91,
            bottom=(mapping_height + 0.18) / figure_height,
            hspace=0.58,
            left=0.07,
            right=0.985,
        )
        _draw_job_mapping(figure, job_mappings, figure_height, mapping_height)

        if save_path:
            directory = os.path.dirname(save_path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            plt.savefig(save_path, dpi=180, bbox_inches='tight')
            print(f'甘特图已保存: {save_path}')

        if show:
            plt.show()
        plt.close(figure)
        return

    crowded_overview = machine_count > 10
    dense_machine_view = machine_count > 20
    row_height = (
        0.48
        if dense_machine_view
        else (0.46 if crowded_overview else 0.42)
    )
    machine_height = max(0.8, row_height * machine_count)
    detail_height = max(1.55, machine_height + 0.65)
    mapping_rows = max(1, math.ceil(len(job_mappings) / 4))
    mapping_height = max(1.05, 0.48 + mapping_rows * 0.15)
    figure_height = 2.45 + detail_height * len(windows) + mapping_height
    figure, axes = plt.subplots(
        nrows=1 + len(windows),
        ncols=1,
        figsize=(20, figure_height),
        gridspec_kw={'height_ratios': [1.55] + [detail_height] * len(windows)},
        squeeze=False,
    )
    axes = axes.ravel()

    overview = axes[0]
    overview_show_y_labels = not crowded_overview
    overview_title = (
        f'总览 · 已排 {len(schedule)} 个任务 · {machine_count} 台设备'
    )
    if dense_machine_view:
        overview_title += '（设备名称见下方详情）'
    _configure_gantt_axes(
        overview,
        machines,
        schedule,
        initial_wip,
        snapshot,
        x_start=x_start,
        x_end=x_end,
        title=overview_title,
        show_start_line=True,
        show_y_labels=overview_show_y_labels,
        y_label_fontsize=7 if crowded_overview else 8,
        y_axis_label='设备' if overview_show_y_labels else None,
    )
    _draw_initial_wip(overview, initial_wip, y_position, snapshot)
    _draw_new_jobs(
        overview,
        schedule,
        y_position,
        priority_colors,
        show_labels=False,
    )
    _gantt_legend(overview, priority_colors, priorities or [])

    for index, (window_start, window_end) in enumerate(windows, start=1):
        axis = axes[index]
        visible_count = int(
            (
                (pd.to_datetime(schedule['开始时间']) < window_end)
                & (pd.to_datetime(schedule['完成时间']) > window_start)
            ).sum()
        ) if not schedule.empty else 0
        title = (
            f'详情 {window_start:%m-%d %H:%M} — {window_end:%m-%d %H:%M}'
            f' · {visible_count} 个任务'
        )
        _configure_gantt_axes(
            axis,
            machines,
            schedule,
            initial_wip,
            snapshot,
            x_start=window_start,
            x_end=window_end,
            title=title,
            show_start_line=window_start <= snapshot <= window_end,
            show_y_labels=True,
            y_label_fontsize=(
                6 if dense_machine_view
                else (7 if crowded_overview else 8)
            ),
        )
        _draw_initial_wip(
            axis,
            initial_wip,
            y_position,
            snapshot,
            window_start=window_start,
            window_end=window_end,
        )
        _draw_new_jobs(
            axis,
            schedule,
            y_position,
            priority_colors,
            window_start=window_start,
            window_end=window_end,
            show_labels=True,
        )

    figure.suptitle(
        station_title,
        fontsize=15,
        fontweight='bold',
        y=0.985,
    )
    figure.text(
        0.5,
        0.955,
        (
            f'排产时间范围 {x_start:%Y-%m-%d %H:%M} — {x_end:%Y-%m-%d %H:%M}'
            f' · {machine_count} 台设备 · 已排 {len(schedule)} 个任务'
        ),
        ha='center',
        fontsize=9,
        color='#52606d',
    )
    figure.text(
        0.01,
        0.003,
        '说明：颜色表示优先级；斜线表示初始 WIP；详情条块显示短编号，完整 job_ID 对照表位于图下方。',
        fontsize=8,
        color='#52606d',
    )
    figure.subplots_adjust(
        top=0.91,
        bottom=(mapping_height + 0.18) / figure_height,
        hspace=0.58,
        left=0.07,
        right=0.985,
    )
    _draw_job_mapping(figure, job_mappings, figure_height, mapping_height)

    if save_path:
        directory = os.path.dirname(save_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        plt.savefig(save_path, dpi=180, bbox_inches='tight')
        print(f'甘特图已保存: {save_path}')

    if show:
        plt.show()
    plt.close(figure)


def _format_time_as_text(frame, columns):
    """将存在的时间列格式化为固定字符串，避免 Excel/平台时区造成显示差异。"""
    for column in columns:
        if column in frame.columns:
            frame[column] = pd.to_datetime(frame[column]).dt.strftime(
                '%Y-%m-%d %H:%M:%S'
            )
    return frame


def _schedule_export_frame(schedule):
    """选择排程导出列，并统一时间文本格式。"""
    frame = schedule.copy()
    if frame.empty:
        return frame
    frame = frame[SCHEDULE_EXPORT_COLUMNS]
    return _format_time_as_text(frame, ['开始时间', '完成时间'])


def _wip_export_frame(initial_wip):
    """把内部 WIP 英文字段改成面向使用者的中文字段。"""
    frame = initial_wip.copy()
    if frame.empty:
        return frame
    frame = frame.rename(columns=WIP_COLUMN_NAMES)
    return _format_time_as_text(frame, ['投产时间', '预计完成时间'])


def _unscheduled_export_frame(unscheduled):
    """只导出未排任务中稳定、可解释的业务字段。"""
    frame = unscheduled.copy()
    if frame.empty:
        return frame
    columns = [
        column for column in UNSCHEDULED_EXPORT_COLUMNS if column in frame.columns
    ]
    return frame[columns]


def _neutralize_formulas(worksheet):
    """将上传数据中的公式单元格改为文本，避免导出文件执行用户输入。"""
    for cells in worksheet:
        for cell in cells:
            if cell.data_type == 'f':
                cell.data_type = 's'


def _auto_width(worksheet):
    """根据单元格文本估算列宽，并限制在 10 到 30 之间。"""
    for column_index in range(1, worksheet.max_column + 1):
        max_length = 0
        for row_index in range(1, worksheet.max_row + 1):
            value = worksheet.cell(row_index, column_index).value
            if value is not None:
                max_length = max(max_length, len(str(value)))
        width = min(max(max_length + 2, 10), 30)
        worksheet.column_dimensions[get_column_letter(column_index)].width = width


def _format_worksheet(worksheet):
    """为导出工作表添加安全处理、冻结行、筛选、列宽和数值格式。"""
    _neutralize_formulas(worksheet)
    worksheet.freeze_panes = 'A2'
    if worksheet.max_row > 1:
        worksheet.auto_filter.ref = worksheet.dimensions

    headers = {
        worksheet.cell(1, column).value: column
        for column in range(1, worksheet.max_column + 1)
    }
    _auto_width(worksheet)

    for name in TIME_COLUMNS:
        if name in headers:
            worksheet.column_dimensions[get_column_letter(headers[name])].width = 21

    if '加工时间(分钟)' in headers:
        column = headers['加工时间(分钟)']
        for row in range(2, worksheet.max_row + 1):
            worksheet.cell(row, column).number_format = '0.00'


def export_schedule(result, station, output_path=None):
    """把单工站排程、初始 WIP 和未排任务写入一个 Excel 工作簿。"""
    if output_path is None:
        output_path = f'{station}_排产方案.xlsx'

    schedule = _schedule_export_frame(result['schedule'])
    initial_wip = _wip_export_frame(result['initial_wip'])
    unscheduled = _unscheduled_export_frame(result['unscheduled_jobs'])

    with pd.ExcelWriter(output_path, engine='openpyxl') as writer:
        schedule.to_excel(writer, sheet_name='排产方案', index=False)
        initial_wip.to_excel(writer, sheet_name='初始WIP', index=False)
        unscheduled.to_excel(writer, sheet_name='未排产任务', index=False)
        for worksheet in writer.book:
            _format_worksheet(worksheet)

    print(f'排产方案已输出: {output_path}')
