// export_mes_excel.py 的 Excel 写入器；从 stdin 接收数据，不接收或保存 Token。
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { constants } from 'node:fs';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const options = {};
for (let i = 2; i < process.argv.length; i += 2) options[process.argv[i]] = process.argv[i + 1];
const modules = options['--node-modules'];
const require = createRequire(path.join(path.resolve(modules), '..', 'mes-export-loader.cjs'));
const { Workbook, SpreadsheetFile } = await import(pathToFileURL(require.resolve('@oai/artifact-tool')).href);
const output = path.resolve(options['--output']);
let source = '';
for await (const chunk of process.stdin) source += chunk;
const data = JSON.parse(source);
const wb = Workbook.create();
const order = ['machine', 'plan_machine', 'wip', 'priority', 'lot_flow'];
const status = wb.worksheets.add('读取状态');
const sheets = {};
const headerColor = '#243C5A';

function cell(value) {
  if (value == null) return null;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new Error('接口包含非有限数值');
    return value;
  }
  if (typeof value === 'boolean') return value;
  let text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  if (text.length > 32767 || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(text)) {
    throw new Error('字段超出 Excel 文本限制');
  }
  // 外部文本即使以 = 开头，也只按文本保存。
  return text.startsWith('=') ? "'" + text : text;
}

function columnName(count) {
  let result = '';
  for (; count > 0; count = Math.floor((count - 1) / 26)) result = String.fromCharCode(65 + (count - 1) % 26) + result;
  return result;
}

function excelDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(value)) return null;
  const parts = value.match(/\d+/g).map(Number);
  const utc = Date.UTC(parts[0], parts[1] - 1, parts[2], parts[3], parts[4], parts[5]);
  if (new Date(utc).toISOString().slice(0, 19).replace('T', ' ') !== value) return null;
  return (utc - Date.UTC(1899, 11, 30)) / 86400000;
}

function styleTable(sheet, rows, cols, freeze = true) {
  const used = sheet.getRangeByIndexes(0, 0, rows, cols);
  used.format.font = { name: 'Arial', size: 11, color: '#172B42' };
  used.format.rowHeight = 23;
  used.format.verticalAlignment = 'center';
  used.format.columnWidth = 24;
  const header = sheet.getRangeByIndexes(0, 0, 1, cols);
  header.format.fill = headerColor;
  header.format.font = { name: 'Arial', size: 11, bold: true, color: '#FFFFFF' };
  header.format.rowHeight = 28;
  header.format.horizontalAlignment = 'center';
  sheet.showGridLines = false;
  if (freeze) sheet.freezePanes.freezeRows(1);
}

status.getRange('A2').values = [['MES 接口实际数据']];
status.getRange('A2').format.font = { name: 'Arial', size: 15, bold: true, color: '#243C5A' };
status.getRange('A4:B6').values = [
  ['采集开始（UTC+8）', data.started_at], ['采集结束（UTC+8）', data.finished_at],
  ['数据说明', '成功接口保留实际记录；失败接口仅保留表头。'],
];
// 显式保存 UTC+8 的墙上时间，避免库把 ISO 文本自动变成未格式化序列值。
status.getRange('B4:B5').values = [data.started_at, data.finished_at].map(value => [excelDate(value.slice(0, 19).replace('T', ' '))]);
status.getRange('B4:B5').setNumberFormat('yyyy-mm-dd hh:mm:ss');
status.getRange('A8:H8').values = [['工作表', '接口', '读取状态', '接口总条数', '导出条数', '读取页数', '状态码', '说明']];
const summary = [];
const rendered = [];
for (const action of order) {
  const item = data.interfaces[action];
  const sheet = wb.worksheets.add(item.sheet_name);
  sheets[action] = sheet;
  const columns = item.columns;
  const rows = item.status === '读取失败' ? [] : item.rows;
  if (rows.length > 1048575 || columns.length > 16384) throw new Error('数据超过 Excel 工作表容量');
  sheet.getRangeByIndexes(0, 0, 1, columns.length).values = [columns.map(([, label]) => cell(label))];
  // 保留 ID 的前导零和原始字符串；JSON 数值仍为 Excel 数值。
  for (let offset = 0; offset < rows.length; offset += 1000) {
    const block = rows.slice(offset, offset + 1000).map(row => columns.map(([key]) => cell(row[key])));
    sheet.getRangeByIndexes(offset + 1, 0, block.length, columns.length).values = block;
  }
  if (rows.length) {
    const table = sheet.tables.add(`A1:${columnName(columns.length)}${rows.length + 1}`, true, 'MES_' + action);
    table.style = 'TableStyleLight1';
    table.showFilterButton = true;
  }
  styleTable(sheet, rows.length + 1, columns.length);
  for (let c = 0; c < columns.length; c++) {
    const [key] = columns[c];
    const range = sheet.getRangeByIndexes(1, c, Math.max(rows.length, 1), 1);
    if (['uph', 'qty', 'priority'].includes(key)) {
      const fractional = rows.some(row => typeof row[key] === 'number' && !Number.isInteger(row[key]));
      range.setNumberFormat(fractional ? '#,##0.00' : '#,##0');
      range.format.horizontalAlignment = 'right';
    } else {
      range.setNumberFormat('@');
      range.format.horizontalAlignment = 'left';
    }
    if (key === 'process_plan') sheet.getRangeByIndexes(0, c, rows.length + 1, 1).format.columnWidth = 42;
    if (key === 'start_time') {
      range.setNumberFormat('yyyy-mm-dd hh:mm:ss');
      for (let r = 0; r < rows.length; r++) {
        const serial = excelDate(rows[r][key]);
        if (serial !== null) sheet.getCell(r + 1, c).values = [[serial]];
      }
      sheet.getRangeByIndexes(0, c, rows.length + 1, 1).format.columnWidth = 27;
    }
  }
  summary.push([item.sheet_name, action, item.status, item.reported_total,
    rows.length, item.pages, item.code, item.note]);
}
status.getRange('A9:H13').values = summary.map(row => row.map(cell));
status.getRange('A15').values = [['来源：MES APS 只读接口']];
status.getRange('A16').values = [[data.base_url]];
status.getRange('A18').values = [['本文件为接口数据导出，尚未转换为 RTD 可直接排产的数据集。']];
status.getRange('A19').values = [['接口无统一快照版本号；采集时间不代表五张表来自同一事务快照。']];
status.showGridLines = false;
status.getRange('A4:H19').format.font = { name: 'Arial', size: 11, color: '#172B42' };
status.getRange('A4:H19').format.rowHeight = 24;
status.getRange('A8:H8').format.fill = headerColor;
status.getRange('A8:H8').format.font = { name: 'Arial', size: 11, bold: true, color: '#FFFFFF' };
status.getRange('A8:H8').format.rowHeight = 30;
status.getRange('A8:H8').format.horizontalAlignment = 'center';
for (const [col, width] of [['A', 29], ['B', 26], ['C', 18], ['D', 15], ['E', 14], ['F', 14], ['G', 12], ['H', 53]]) {
  status.getRange(`${col}1:${col}19`).format.columnWidth = width;
}
status.getRange('D9:G13').setNumberFormat('#,##0');
status.getRange('H9:H13').format.wrapText = true;
status.getRange('A9:H13').format.rowHeight = 42;
status.getRange('C9:C13').conditionalFormats.add('containsText', {
  text: '读取失败', format: { fill: '#FCE8E6', font: { color: '#A52A24', bold: true } },
});
wb.recalculate();
// 公共读取 API 核对关键表头与首尾记录，不输出原始生产数据。
await wb.inspect({ kind: 'region', sheetId: '读取状态', range: 'A8:H13', maxChars: 1000 });
for (const action of order) {
  const item = data.interfaces[action];
  const actual = sheets[action].getRangeByIndexes(0, 0, 1, item.columns.length).values[0];
  if (actual.length !== item.columns.length) throw new Error('工作表列数校验失败');
}
if (options['--preview-dir']) {
  await fs.mkdir(options['--preview-dir'], { recursive: true });
  for (const [name, range, filename] of [['读取状态', 'A1:H19', 'status.png'],
    ...order.map(action => [data.interfaces[action].sheet_name,
      `A1:${columnName(data.interfaces[action].columns.length)}${Math.min(data.interfaces[action].rows.length + 1, 7)}`,
      action + '.png'])]) {
    const blob = await wb.render({ sheetName: name, range, scale: 1.5, format: 'png' });
    await fs.writeFile(path.join(options['--preview-dir'], filename), new Uint8Array(await blob.arrayBuffer()));
    rendered.push(filename);
  }
}
const temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'mes-xlsx-'));
try {
  const staged = path.join(temporary, 'export.xlsx');
  await (await SpreadsheetFile.exportXlsx(wb)).save(staged);
  await fs.copyFile(staged, output, constants.COPYFILE_EXCL);
} finally {
  await fs.rm(temporary, { recursive: true, force: true });
}
console.log(JSON.stringify({sheets: summary.map(row => ({name: row[0], status: row[2], rows: row[4]})), previews: rendered}));
