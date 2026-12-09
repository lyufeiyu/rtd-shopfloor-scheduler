"""排产工作簿的共用显示格式。"""

from datetime import datetime

from openpyxl.utils import get_column_letter


TIME_COLUMNS = {
    '开始时间', '完成时间', '结束时间', '投产时间', '预计完成时间',
    'start_time', 'finish_time', '就绪时间', '发料时间', '预计完工',
}
TIME_FORMAT = 'yyyy-mm-dd hh:mm:ss'
SUMMARY_WORKBOOK_VERSION = 2


def format_worksheet(worksheet):
    """统一冻结、筛选、列宽和显示格式，避免把上传文本当作公式。"""
    worksheet.freeze_panes = 'A2'
    if worksheet.max_row > 1:
        worksheet.auto_filter.ref = worksheet.dimensions

    for column in worksheet.iter_cols():
        head = column[0]
        width = max((len(str(cell.value)) for cell in column if cell.value is not None), default=0)
        dimension = worksheet.column_dimensions[get_column_letter(head.column)]
        dimension.width = 26 if head.value in TIME_COLUMNS else min(max(width + 2, 10), 30)
        for cell in column:
            if cell.data_type == 'f':
                cell.data_type = 's'
        if head.value in TIME_COLUMNS:
            for cell in column[1:]:
                cell.number_format = TIME_FORMAT
        elif head.value == '加工时间(分钟)':
            for cell in column[1:]:
                cell.number_format = '0.00'


def format_summary_workbook(workbook):
    """保留排产明细页，并把历史在制记录的时间文本恢复成日期时间。"""
    for name in ('评价指标', '设备指标'):
        if name in workbook:
            del workbook[name]

    if '初始WIP' in workbook:
        for head, *cells in workbook['初始WIP'].iter_cols():
            if head.value in TIME_COLUMNS:
                for cell in cells:
                    if isinstance(cell.value, str):
                        try:
                            value = datetime.fromisoformat(cell.value)
                        except ValueError:
                            continue
                        if value.tzinfo is None:
                            cell.value = value
    for worksheet in workbook:
        format_worksheet(worksheet)
