"""RTD 本地产品服务。仅开放显式静态文件和业务 API，算法与日志不提供 HTTP 访问。"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import mimetypes
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import uuid
from urllib.parse import unquote, urlsplit, quote
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from algorithm.workbook_format import SUMMARY_WORKBOOK_VERSION, format_summary_workbook

STORAGE=ROOT/'storage'
MAX_UPLOAD=20*1024*1024

SHEET_MAPPING = {
    '3-设备表': '设备表',
    '5-工艺路线-设备表': '工艺路线设备表',
    '6-WIP在制表': 'WIP在制表',
    '7-优先级': '优先级表',
    '8-制造单批次流转表': '批次流转表',
}


def table_definition(label, description, fields):
    return dict(label=label, description=description, columns=[
        dict(name=name, type=kind, required=required, hint=hint)
        for name, kind, required, hint in fields
    ])


TABLE_DEFS = {
    '设备表': table_definition('设备表', '设备、工站和工艺对应的实际产能。', [
        ('设备名', '字符串', True, '设备或外协线编号'),
        ('设备产能UPH', '正数', False, '设备每小时产能。TP 外协线可留空。'),
        ('设备状态', '字符串', True, '生产、空闲或其他不可用状态'),
        ('工站', '字符串', True, 'DB、WB、MD、TP、CP 或 TS'),
        ('工艺', '字符串', True, '与工艺路线设备表一致'),
        ('实际产能', '正数', True, '厂内工站按件/班，TP 按同一外协线的件/日。'),
    ]),
    '工艺路线设备表': table_definition('工艺路线-设备表', 'SOT-23-13R 各工序可用的设备和工艺。', [
        ('工艺路线', '字符串', True, '以 SOT-23-13R 开头'),
        ('工站', '字符串', True, 'DB、WB、MD、TP、CP 或 TS'),
        ('设备', '字符串', True, '每行一个设备，设备需在设备表中登记。'),
        ('工艺', '字符串', True, '与设备表中的工艺一致'),
    ]),
    'WIP在制表': table_definition('WIP在制表', '快照时已投产的批次。没有在制批次时可只保留表头。', [
        ('制造单号', '字符串', True, '制造单编号'),
        ('批次', '字符串', True, '批次号，需和批次流转表一致。'),
        ('设备', '字符串', True, '当前加工设备'),
        ('工站', '字符串', True, '在制工站'),
        ('工艺路线', '字符串', True, '当前批次的工艺路线'),
        ('投产时间', '日期时间', True, '快照时刻或更早的北京时间'),
        ('数量', '正整数', True, '在制批次数量'),
    ]),
    '优先级表': table_definition('优先级表', '各制造单的排产优先级，数字越大越优先。', [
        ('制造单号', '字符串', True, '制造单编号'),
        ('优先级', '数字', True, '制造单的优先级'),
    ]),
    '批次流转表': table_definition('批次流转表', '批次、数量和六工站流转状态。', [
        ('制造单号', '字符串', True, '制造单编号'),
        ('批次', '字符串', True, '批次号'),
        ('数量', '正整数', True, '批次数量'),
        ('工艺路线', '字符串', True, '以 SOT-23-13R 开头'),
        ('已完成工站', '字符串', False, '尚未进第一站时可留空。'),
        ('下一工站', '字符串', True, '六工站之一，已到出货站填 OUTGOING。'),
    ]),
}

STATIC={
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/index.html': ('index.html', 'text/html; charset=utf-8'),
    '/app.js': ('app.js', 'application/javascript; charset=utf-8'),
    '/flow.js': ('flow.js', 'application/javascript; charset=utf-8'),
    '/overview.js': ('overview.js', 'application/javascript; charset=utf-8'),
    '/flow.css': ('flow.css', 'text/css; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
    '/format.css': ('format.css', 'text/css; charset=utf-8'),
    '/workspace.css': ('workspace.css', 'text/css; charset=utf-8'),
    '/assistant.js': ('assistant.js', 'application/javascript; charset=utf-8')
}
POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix='rtd-job')
UPLOAD_LOCK=threading.BoundedSemaphore(1)
JOB_LOCK=threading.Lock()

def algorithm_python():
    """后台子进程使用含排产绘图库的解释器，服务进程仍使用自身 SQLite 正常的解释器。"""
    configured=os.environ.get('RTD_ALGORITHM_PYTHON')
    candidates=[configured] if configured else []
    candidates += [sys.executable, '/Users/feiyulv/miniconda3/bin/python']
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return sys.executable

def now(): return datetime.now(timezone.utc).isoformat()
def public_job(row):
    row=dict(row)
    status=row['status']
    progress=dict(percent=0,stage='queued',message='任务已进入队列，等待计算资源')
    if status in ('running','failed'):
        progress=dict(percent=2,stage='loading',message='正在准备排产环境')
        try: progress=read_json(STORAGE/'runs'/row['id']/'progress.json')
        except (OSError,ValueError): pass
    if status=='succeeded': progress=dict(percent=100,stage='done',message='方案与下载文件已就绪')
    if status=='failed': progress['message']=row.get('error') or '排产未完成，请重新提交'
    row['progress']=progress
    return row
def read_json(path): return json.loads(Path(path).read_text(encoding='utf-8'))


def formatted_summary(content):
    from openpyxl import load_workbook
    output = BytesIO()
    with closing(load_workbook(BytesIO(content))) as book:
        format_summary_workbook(book)
        book.save(output)
    return output.getvalue()


def read_result_download(directory, name, result):
    """新版直接下载。历史任务按当前样式导出 Excel，保留原存档。"""
    path = directory/name
    if result.get('summaryWorkbookVersion') == SUMMARY_WORKBOOK_VERSION or name not in ('summary.xlsx', 'results.zip'):
        return path.read_bytes()
    if name == 'summary.xlsx':
        return formatted_summary(path.read_bytes())

    output = BytesIO()
    with zipfile.ZipFile(path) as saved, zipfile.ZipFile(output, 'w') as archive:
        archive.comment = saved.comment
        for entry in saved.infolist():
            contents = saved.read(entry)
            if entry.filename == 'summary.xlsx':
                contents = formatted_summary(contents)
            archive.writestr(entry, contents)
    return output.getvalue()


def db():
    connection=sqlite3.connect(STORAGE/'state.sqlite',timeout=20)
    connection.row_factory=sqlite3.Row
    return connection
def query(sql,params=(),one=False):
    with db() as conn:
        rows=conn.execute(sql,params).fetchall()
    return (dict(rows[0]) if rows else None) if one else [dict(r) for r in rows]
def write(sql,params=()):
    with db() as conn: conn.execute(sql,params)
def dataset_available(dataset_id):
    folder=STORAGE/'datasets'/dataset_id
    return all((folder/name).is_file() for name in ('input.xlsx','metadata.json','dashboard.json'))
def table_available(table_id):
    return (STORAGE/'tables'/table_id/'data.json').is_file()

def discard_upload_folder(parent, record_id):
    root=(STORAGE/parent).resolve()
    folder=(root/record_id).resolve()
    if not re.fullmatch('[a-f0-9]{32}',record_id) or folder.parent!=root:
        logging.warning('unexpected_upload_path id=%s',record_id)
        return
    try:
        if folder.exists(): shutil.rmtree(folder)
    except OSError:
        logging.warning('upload_file_cleanup_pending id=%s',record_id,exc_info=True)

def public_datasets():
    items=[];missing=[];invalid=[]
    for row in query('SELECT * FROM datasets WHERE deleted_at IS NULL ORDER BY created_at DESC'):
        if not dataset_available(row['id']):
            missing.append(row['id'])
            continue
        try:
            items.append(public_dataset(row))
        except (OSError,ValueError):
            invalid.append(row['id'])
            logging.warning('invalid_dataset_skipped id=%s',row['id'],exc_info=True)
    warnings=[]
    if missing:
        logging.warning('orphan_datasets_skipped count=%s',len(missing))
        warnings.append(f'已跳过 {len(missing)} 个文件不完整的数据集；请重新上传对应 Excel，或恢复与数据库匹配的完整 storage 目录。')
    if invalid:
        warnings.append(f'已跳过 {len(invalid)} 个元数据损坏的数据集；请重新上传对应 Excel。')
    return dict(items=items,warnings=warnings)
def public_jobs():
    items=[];orphaned=[];missing_results=[]
    for row in query('''SELECT j.*, d.filename AS dataset_filename
                        FROM jobs j LEFT JOIN datasets d ON d.id=j.dataset_id
                        ORDER BY j.created_at DESC'''):
        if not dataset_available(row['dataset_id']):
            orphaned.append(row['id'])
            continue
        if row['status']=='succeeded' and not (STORAGE/'runs'/row['id']/'result.json').is_file():
            missing_results.append(row['id'])
            continue
        items.append(public_job(row))
    if orphaned: logging.warning('orphan_jobs_skipped count=%s',len(orphaned))
    if missing_results: logging.warning('jobs_without_results_skipped count=%s',len(missing_results))
    warnings=[]
    skipped=len(orphaned)+len(missing_results)
    if skipped:
        warnings.append(f'已跳过 {skipped} 条关联数据或排产结果文件缺失的任务记录。')
    return dict(items=items,warnings=warnings)
def public_dataset(row):
    meta=read_json(STORAGE/'datasets'/row['id']/'metadata.json')
    return {**meta,**row}

@lru_cache(maxsize=8)
def workbook_orders(path):
    """旧方案仅保存制造单号，从该任务自己的原始工作簿补齐展示字段。"""
    from openpyxl import load_workbook
    book=load_workbook(path,read_only=True,data_only=True)
    try:
        if '2-制造单' not in book.sheetnames: return {}
        rows=book['2-制造单'].values
        headers=next(rows,())
        if '制造单号' not in headers: return {}
        cols={name:i for i,name in enumerate(headers) if name in ('制造单号','客户订单号','订单号','封装形式')}
        orders={}
        for row in rows:
            fields={name:str(row[i]).strip() for name,i in cols.items() if row[i] is not None}
            if fields.get('制造单号'):
                orders[fields['制造单号']]=dict(package=fields.get('封装形式'),order=fields.get('客户订单号') or fields.get('订单号'))
        return orders
    finally:
        book.close()

def write_dataset_priority(dataset_id, order, priority):
    """把制造单的新优先级写回数据集的 input.xlsx，保证重新排产读取到最新值。"""
    from openpyxl import load_workbook
    path = STORAGE/'datasets'/dataset_id/'input.xlsx'
    sheet_name = next((name for name, kind in SHEET_MAPPING.items() if kind == '优先级表'), '7-优先级')
    book = load_workbook(path)
    try:
        if sheet_name not in book.sheetnames:
            raise ValueError('数据集中缺少「7-优先级」工作表。')
        sheet = book[sheet_name]
        headers = [str(c.value).strip() if c.value is not None else '' for c in next(sheet.iter_rows(min_row=1, max_row=1))]
        if headers.count('制造单号') != 1 or headers.count('优先级') != 1:
            raise ValueError('「7-优先级」缺少「制造单号」或「优先级」表头。')
        order_col, priority_col = headers.index('制造单号'), headers.index('优先级')
        matched = None
        for row in sheet.iter_rows(min_row=2):
            value = row[order_col].value
            if value is not None and str(value).strip() == order:
                matched = row
                break
        if matched is None:
            raise ValueError(f'数据集中未找到制造单号「{order}」，请重新提取数据表。')
        matched[priority_col].value = priority
        book.save(path)
    finally:
        book.close()

def child(action,dataset,out,extra,timeout):
    out.mkdir(parents=True,exist_ok=True)
    with (out/'worker.log').open('ab') as log:
        return subprocess.run([algorithm_python(),'-B',str(ROOT/'algorithm'/'product_runner.py'),action,
            str(dataset),str(out),*extra],cwd=str(ROOT/'algorithm'),stdout=log,stderr=subprocess.STDOUT,
            timeout=timeout,check=False).returncode

def execute_job(job_id):
    row=query('SELECT * FROM jobs WHERE id=?',(job_id,),one=True)
    out=STORAGE/'runs'/job_id
    write("UPDATE jobs SET status='running', started_at=? WHERE id=?",(now(),job_id))
    logging.info('job_started id=%s dataset=%s strategy=%s station=%s',job_id,row['dataset_id'],row['strategy'],row['station'])
    try:
        code=child('run',STORAGE/'datasets'/row['dataset_id']/'input.xlsx',out,
            ['--strategy',row['strategy'],'--station',row['station']],180)
        if code: raise RuntimeError(f'worker exit {code}')
        read_json(out/'result.json')
        write("UPDATE jobs SET status='succeeded', finished_at=? WHERE id=?",(now(),job_id))
        logging.info('job_succeeded id=%s',job_id)
    except Exception:
        logging.exception('job_failed id=%s',job_id)
        write("UPDATE jobs SET status='failed', finished_at=?, error=? WHERE id=?",(now(),'本次排产未完成，请重试或联系管理员并提供任务编号。',job_id))

def check_workbook(path):
    try:
        with zipfile.ZipFile(path) as archive:
            files=archive.infolist()
            if len(files)>3000 or sum(f.file_size for f in files)>100*1024*1024:
                raise ValueError('工作簿解压后过大，请拆分数据。')
            if '[Content_Types].xml' not in archive.namelist() or 'xl/workbook.xml' not in archive.namelist():
                raise ValueError('请选择有效的 .xlsx 工作簿。')
            if any('vbaProject' in f.filename for f in files): raise ValueError('不支持包含宏的工作簿。')
    except zipfile.BadZipFile as exc: raise ValueError('文件不是有效的 Excel 工作簿。') from exc

def worksheet_data(sheet, table_type):
    definition = TABLE_DEFS[table_type]
    rows = sheet.values
    header = [str(value).strip() if value is not None else '' for value in next(rows, ())]
    columns = [field['name'] for field in definition['columns']]
    indices = []
    for name in columns:
        if header.count(name) != 1:
            raise ValueError(f'「{definition["label"]}」需要唯一的「{name}」表头。')
        indices.append(header.index(name))

    records = []
    for index, row in enumerate(rows, 2):
        if index > 30001:
            raise ValueError('单张工作表最多支持 30,000 行。')
        if not any(value is not None for value in row):
            continue
        record = {}
        for field, column in zip(definition['columns'], indices):
            name, kind = field['name'], field['type']
            value = row[column]
            if value is None or isinstance(value, str) and not value.strip():
                if field['required'] or (name == '设备产能UPH' and str(row[header.index('工站')]).strip() != 'TP'):
                    raise ValueError(f'「{definition["label"]}」第 {index} 行「{name}」不能为空。')
                record[name] = None
                continue
            try:
                if kind == '日期时间':
                    datetime_value = datetime.fromisoformat(str(value).replace('/', '-'))
                    value = datetime_value.isoformat()
                elif kind in ('数字', '正数', '正整数'):
                    numeric = float(value)
                    if not math.isfinite(numeric) or (kind != '数字' and numeric <= 0):
                        raise ValueError()
                    if kind == '正整数':
                        if not numeric.is_integer():
                            raise ValueError()
                        value = int(numeric)
                    else:
                        value = numeric
                else:
                    value = str(value).strip()
            except (ValueError, TypeError):
                raise ValueError(f'「{definition["label"]}」第 {index} 行「{name}」应为{kind}。') from None
            record[name] = value
        records.append(record)
    if not records and table_type != 'WIP在制表':
        raise ValueError(f'「{definition["label"]}」没有数据。')
    return dict(columns=columns, rows=len(records), records=records, definition=definition)


def validate_single_table(filepath, table_type):
    from openpyxl import load_workbook
    with filepath.open('rb') as stream, closing(load_workbook(stream, read_only=True, data_only=True)) as book:
        sheet_name = next(name for name, kind in SHEET_MAPPING.items() if kind == table_type)
        return worksheet_data(book[sheet_name] if sheet_name in book else book.worksheets[0], table_type)


def extract_tables_from_dataset(dataset_id):
    from openpyxl import load_workbook
    dataset_dir = STORAGE/'datasets'/dataset_id
    if read_json(dataset_dir/'metadata.json').get('format') != 'sot23-shift-mes':
        return []
    tables_dir = STORAGE/'tables'
    staged = []
    old = []
    committed = False
    try:
        with (dataset_dir/'input.xlsx').open('rb') as stream, closing(load_workbook(stream, read_only=True, data_only=True)) as book:
            for sheet_name, table_type in SHEET_MAPPING.items():
                data = worksheet_data(book[sheet_name], table_type)
                tid = uuid.uuid4().hex
                staged.append((tid, table_type, data['rows']))
                (tables_dir/tid).mkdir(parents=True)
                (tables_dir/tid/'data.json').write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        with db() as conn:
            old = [r['id'] for r in conn.execute("SELECT id FROM tables WHERE dataset_id=? AND source='自动提取'", (dataset_id,))]
            conn.execute("DELETE FROM tables WHERE dataset_id=? AND source='自动提取'", (dataset_id,))
            current = now()
            conn.executemany('INSERT INTO tables (id,type,dataset_id,source,rows_count,created_at,updated_at) VALUES (?,?,?,?,?,?,?)',
                             [(tid, kind, dataset_id, '自动提取', count, current, current) for tid, kind, count in staged])
        committed = True
    finally:
        for tid in (old if committed else [row[0] for row in staged]):
            discard_upload_folder('tables', tid)
    return [dict(id=tid, type=kind, label=TABLE_DEFS[kind]['label'], rows=count,
                 source='from_unified', dataset_id=dataset_id) for tid, kind, count in staged]


def assemble_dataset_from_tables(dataset_id='', snapshot=''):
    from openpyxl import Workbook

    tables = query('SELECT * FROM tables ORDER BY created_at DESC, id DESC')
    if not dataset_id and not snapshot:
        dataset_id = next((row['dataset_id'] for row in tables if row['dataset_id'] and table_available(row['id'])), '')
    source = None
    if dataset_id:
        row = query('SELECT * FROM datasets WHERE id=? AND deleted_at IS NULL', (dataset_id,), one=True)
        if not row or not dataset_available(dataset_id):
            raise ValueError('用于组装的数据集不可用。')
        source = public_dataset(row)
        if source.get('format') != 'sot23-shift-mes':
            raise ValueError('请选择 SOT-23-13R 数据集进行组装。')
        snapshot = source['snapshot']
    try:
        moment = datetime.fromisoformat(snapshot)
        if moment.tzinfo is not None or ('T' not in snapshot and ' ' not in snapshot):
            raise ValueError()
    except (TypeError, ValueError):
        raise ValueError('请填写北京时间的排产快照，精确到分钟或秒。') from None

    selected = {}
    for row in tables:
        kind = row['type']
        if kind in TABLE_DEFS and kind not in selected and (not row['dataset_id'] or row['dataset_id'] == dataset_id) and table_available(row['id']):
            selected[kind] = read_json(STORAGE/'tables'/row['id']/'data.json')
    missing = [TABLE_DEFS[kind]['label'] for kind in TABLE_DEFS if kind not in selected]
    if missing:
        raise ValueError('请先导入这几张表：' + '、'.join(missing))

    new_id = uuid.uuid4().hex
    dataset_dir = STORAGE/'datasets'/new_id
    dataset_dir.mkdir(parents=True)
    xlsx_path = dataset_dir/'input.xlsx'
    try:
        book = Workbook()
        book.active.title = '数据概览'
        book.active['A1'] = f'SOT-23-13R MES 快照｜{moment:%Y-%m-%d %H:%M:%S}'
        for sheet_name, kind in SHEET_MAPPING.items():
            sheet = book.create_sheet(sheet_name)
            columns = [c['name'] for c in TABLE_DEFS[kind]['columns']]
            sheet.append(columns)
            for row in selected[kind]['records']:
                sheet.append([row.get(col) for col in columns])
                for cell in sheet[sheet.max_row]:
                    if cell.data_type == 'f':
                        cell.data_type = 's'
        book.save(xlsx_path)
        if child('validate', xlsx_path, dataset_dir, [], 45):
            error_path = dataset_dir/'error.json'
            message = read_json(error_path)['message'] if error_path.exists() else '组装后的工作簿无法解析。'
            raise ValueError(message)
        write('INSERT INTO datasets (id,filename,created_at,size) VALUES (?,?,?,?)',
              (new_id, 'SOT-23-13R_从数据表组装.xlsx', now(), xlsx_path.stat().st_size))
    except Exception:
        discard_upload_folder('datasets', new_id)
        raise
    try:
        extract_tables_from_dataset(new_id)
    except Exception:
        logging.exception('assemble_extract_failed id=%s', new_id)
    return public_dataset(query('SELECT * FROM datasets WHERE id=?', (new_id,), one=True))

class Handler(BaseHTTPRequestHandler):
    server_version='RTD'
    def log_message(self,fmt,*args): logging.info('http %s',fmt%args)
    def send_bytes(self,data,content_type='application/json; charset=utf-8',status=200,download=None):
        self.send_response(status);self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(data)));self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'")
        if download: self.send_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(download,safe=''))
        self.end_headers();self.wfile.write(data)
    def json(self,payload,status=200): self.send_bytes(json.dumps(payload,ensure_ascii=False,allow_nan=False).encode(),status=status)
    def error(self,message,status=400): self.json(dict(error=dict(message=message)),status)
    def do_GET(self):
        try: self.get()
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception:
            logging.exception('get_failed');self.error('服务暂时无法读取数据，请稍后重试。',500)
    def get(self):
        path=urlsplit(self.path).path
        # if path in STATIC:
        #     file=ROOT/'frontend'/STATIC[path]
        #     return self.send_bytes(file.read_bytes(),mimetypes.guess_type(file)[0] or 'text/plain')
        if path in STATIC:
            name, ctype = STATIC[path]
            file = ROOT / 'frontend' / name
            return self.send_bytes(file.read_bytes(), ctype)
        if path=='/api/health': return self.json(dict(status='ok'))
        if path=='/api/datasets': return self.json(public_datasets())
        if path=='/api/jobs': return self.json(public_jobs())
        if path=='/api/tables':
            items=[];skipped=0
            for r in query('SELECT * FROM tables ORDER BY created_at DESC, id DESC'):
                if not table_available(r['id']):
                    skipped+=1
                    continue
                d=dict(r)
                d['rows']=d.pop('rows_count',0)
                items.append(d)
            if skipped: logging.warning('orphan_tables_skipped count=%s',skipped)
            return self.json(dict(items=items))
        if path=='/api/tables/defs':
            return self.json(dict(defs={k:{'label':v['label'],'description':v['description'],'columns':v['columns']} for k,v in TABLE_DEFS.items()}))
        match=re.fullmatch(r'/api/tables/([a-f0-9]{32})',path)
        if match:
            row=query('SELECT * FROM tables WHERE id=?',(match[1],),one=True)
            if not row: return self.error('数据表不存在。',404)
            if not table_available(row['id']): return self.error('数据表文件已丢失，请重新导入。',404)
            data=read_json(STORAGE/'tables'/row['id']/'data.json')
            return self.json(dict(**row,**data))
        match=re.fullmatch(r'/api/datasets/([a-f0-9]{32})/dashboard',path)
        if match:
            row=query('SELECT * FROM datasets WHERE id=? AND deleted_at IS NULL',(match[1],),one=True)
            if not row: return self.error('数据集不存在。',404)
            if not dataset_available(row['id']): return self.error('数据集文件已丢失，请重新导入。',404)
            return self.json(read_json(STORAGE/'datasets'/row['id']/'dashboard.json'))
        match=re.fullmatch(r'/api/jobs/([a-f0-9]{32})(?:/(result|files/([a-z0-9.-]+)))?',path)
        if match:
            row=query('SELECT * FROM jobs WHERE id=?',(match[1],),one=True)
            if not row: return self.error('任务不存在。',404)
            if not dataset_available(row['dataset_id']): return self.error('任务关联的数据集文件已丢失。',404)
            if not match[2]: return self.json(public_job(row))
            if row['status']!='succeeded': return self.error('排产结果尚未就绪。',409)
            out=STORAGE/'runs'/row['id']
            if not (out/'result.json').is_file(): return self.error('排产结果文件已丢失。',404)
            result=read_json(out/'result.json')
            if match[2]=='result':
                if result.get('batchFlow'):
                    dataset=query('SELECT filename FROM datasets WHERE id=?',(row['dataset_id'],),one=True)
                    if dataset: result['batchFlow']['workbook']=dataset['filename']
                elif result.get('schedule') and 'orderDetails' not in result:
                    try:
                        orders=workbook_orders(STORAGE/'datasets'/row['dataset_id']/'input.xlsx')
                        ids={str(r.get('制造单号','')) for r in result['schedule']}
                        result['orderDetails']={k:orders[k] for k in ids if k in orders}
                    except (OSError,ValueError,zipfile.BadZipFile):
                        logging.warning('order_summary_unavailable dataset=%s',row['dataset_id'],exc_info=True)
                return self.json(result)
            files={f['id']:f['name'] for f in result['files']};files['results.zip']='排产结果包.zip'
            name=match[3]
            if name not in files: return self.error('文件不存在。',404)
            return self.send_bytes(read_result_download(out,name,result),
                                   mimetypes.guess_type(name)[0] or 'application/octet-stream',download=files[name])
        self.error('页面或资源不存在。',404)
    def local_request(self):
        host=self.headers.get('Host','');origin=self.headers.get('Origin')
        return host in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'} and (not origin or origin=='http://'+host)
    def do_POST(self):
        if not self.local_request():
            return self.error('不允许跨站提交请求。',403)
        try:
            path=urlsplit(self.path).path
            if path=='/api/datasets': return self.upload()
            if path=='/api/jobs': return self.create_job()
            if path=='/api/tables': return self.upload_table()
            match=re.fullmatch(r'/api/tables/([a-f0-9]{32})/priority',path)
            if match: return self.update_priority(match[1])
            if path in ('/api/tables/from-unified','/api/tables/assemble'):
                with UPLOAD_LOCK:
                    return self.extract_unified() if path.endswith('from-unified') else self.assemble_dataset()
            return self.error('接口不存在。',404)
        except (ValueError,json.JSONDecodeError) as exc: self.error(str(exc))
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception:
            logging.exception('post_failed');self.error('请求未完成，请稍后重试。',500)
    def do_DELETE(self):
        if not self.local_request():
            return self.error('不允许跨站提交请求。',403)
        try:
            path=urlsplit(self.path).path
            match=re.fullmatch(r'/api/(datasets|tables)/([a-f0-9]{32})',path)
            if not match: return self.error('接口不存在。',404)
            kind, record_id=match.groups()
            folders=[]
            with UPLOAD_LOCK, JOB_LOCK, db() as conn:
                if kind=='datasets':
                    linked=conn.execute('SELECT 1 FROM jobs WHERE dataset_id=? LIMIT 1',(record_id,)).fetchone()
                    if linked:
                        conn.execute('UPDATE datasets SET deleted_at=COALESCE(deleted_at,?) WHERE id=?',(now(),record_id))
                    else:
                        deleted=conn.execute('DELETE FROM datasets WHERE id=?',(record_id,))
                        if deleted.rowcount: folders.append(('datasets',record_id))
                    folders.extend(('tables',r['id']) for r in conn.execute('SELECT id FROM tables WHERE dataset_id=?',(record_id,)))
                    conn.execute('DELETE FROM tables WHERE dataset_id=?',(record_id,))
                else:
                    deleted=conn.execute('DELETE FROM tables WHERE id=?',(record_id,))
                    if deleted.rowcount: folders.append(('tables',record_id))
            for parent, removed in folders:
                discard_upload_folder(parent,removed)
            self.json(dict(status='deleted'))
        except (ValueError,json.JSONDecodeError) as exc: self.error(str(exc))
        except (BrokenPipeError,ConnectionResetError): pass
        except Exception:
            logging.exception('delete_failed');self.error('删除未完成，请稍后重试。',500)
    def body(self,limit):
        length=int(self.headers.get('Content-Length','0'))
        if length<=0 or length>limit: raise ValueError(f'请求内容为空或超过 {limit//1024//1024 or 1} MB 限制。')
        self.connection.settimeout(30)
        data=self.rfile.read(length)
        if len(data)!=length: raise ValueError('上传中断，请重新选择文件。')
        return data
    def upload(self):
        if not UPLOAD_LOCK.acquire(blocking=False): return self.error('正在校验另一个数据集，请稍后重试。',429)
        dataset_id=None
        registered=False
        try:
            filename=Path(unquote(self.headers.get('X-Upload-Name',''))).name
            if not filename.lower().endswith('.xlsx') or len(filename)>180: raise ValueError('仅支持 .xlsx 文件。')
            data=self.body(MAX_UPLOAD);dataset_id=uuid.uuid4().hex
            directory=STORAGE/'datasets'/dataset_id;directory.mkdir(parents=True)
            file=directory/'input.xlsx';file.write_bytes(data)
            check_workbook(file)
            logging.info('dataset_upload id=%s bytes=%s',dataset_id,len(data))
            code=child('validate',file,directory,[],45)
            if code:
                error=read_json(directory/'error.json')['message'] if (directory/'error.json').exists() else '工作簿无法解析，请检查 Excel 文件和日期字段。'
                logging.warning('dataset_rejected id=%s error=%s',dataset_id,error)
                return self.error(error,422)
            write('INSERT INTO datasets (id,filename,created_at,size) VALUES (?,?,?,?)',(dataset_id,filename,now(),len(data)))
            registered=True
            try:
                extracted=extract_tables_from_dataset(dataset_id)
                logging.info('dataset_extract_tables id=%s count=%s',dataset_id,len(extracted))
            except Exception:
                logging.exception('extract_tables_failed id=%s',dataset_id)
            self.json(public_dataset(query('SELECT * FROM datasets WHERE id=?',(dataset_id,),one=True)),201)
        finally:
            if dataset_id and not registered:
                discard_upload_folder('datasets',dataset_id)
            UPLOAD_LOCK.release()
    def upload_table(self):
        if not UPLOAD_LOCK.acquire(blocking=False): return self.error('正在处理另一个上传，请稍后重试。',429)
        tid=None
        registered=False
        try:
            table_type=unquote(self.headers.get('X-Table-Type',''))
            filename=Path(unquote(self.headers.get('X-Upload-Name',''))).name
            if not filename.lower().endswith('.xlsx') or len(filename)>180: raise ValueError('仅支持 .xlsx 文件。')
            if table_type not in TABLE_DEFS:
                return self.error(f'未知的表类型：{table_type}，支持的类型：{", ".join(TABLE_DEFS.keys())}',400)
            data=self.body(MAX_UPLOAD);tid=uuid.uuid4().hex
            tables_dir=STORAGE/'tables';tables_dir.mkdir(parents=True,exist_ok=True)
            table_dir=tables_dir/tid;table_dir.mkdir(parents=True)
            file=table_dir/'input.xlsx';file.write_bytes(data)
            check_workbook(file)
            result=validate_single_table(file,table_type)
            (table_dir/'data.json').write_text(json.dumps(result,ensure_ascii=False,allow_nan=False),encoding='utf-8')
            write('INSERT INTO tables (id,type,dataset_id,source,rows_count,created_at,updated_at,filename) VALUES (?,?,?,?,?,?,?,?)',
                  (tid,table_type,'','手动导入',result['rows'],now(),now(),filename))
            registered=True
            logging.info('table_upload id=%s type=%s rows=%s',tid,table_type,result['rows'])
            self.json(dict(id=tid,type=table_type,label=TABLE_DEFS[table_type]['label'],rows=result['rows'],source='manual'),201)
        finally:
            if tid and not registered:
                discard_upload_folder('tables',tid)
            UPLOAD_LOCK.release()
    def extract_unified(self):
        payload=json.loads(self.body(8192))
        if not isinstance(payload,dict):
            raise ValueError('参数格式错误。')
        dataset_id=payload.get('dataset_id')
        if not isinstance(dataset_id,str) or not re.fullmatch('[a-f0-9]{32}',dataset_id):
            raise ValueError('请先选择数据集。')
        row=query('SELECT * FROM datasets WHERE id=? AND deleted_at IS NULL',(dataset_id,),one=True)
        if not row: return self.error('数据集不存在。',404)
        if not dataset_available(dataset_id): return self.error('数据集文件已丢失，请重新导入。',404)
        try:
            results=extract_tables_from_dataset(dataset_id)
            self.json(dict(status='ok',items=results))
        except Exception as e:
            self.error(str(e))
    def assemble_dataset(self):
        payload=json.loads(self.body(8192)) if self.headers.get('Content-Length','0')!='0' else {}
        if not isinstance(payload,dict):
            raise ValueError('参数格式错误。')
        dataset_id=payload.get('dataset_id','')
        snapshot=payload.get('snapshot','')
        if not isinstance(dataset_id,str) or (dataset_id and not re.fullmatch('[a-f0-9]{32}',dataset_id)):
            raise ValueError('数据集编号无效。')
        if not isinstance(snapshot,str):
            raise ValueError('排产快照格式无效。')
        self.json(assemble_dataset_from_tables(dataset_id,snapshot),201)

    def update_priority(self, table_id):
        payload = json.loads(self.body(8192))
        if not isinstance(payload, dict):
            raise ValueError('参数格式错误。')
        order = payload.get('order')
        if not isinstance(order, str) or not order.strip():
            raise ValueError('制造单号不能为空。')
        try:
            numeric = float(payload.get('priority'))
            if not math.isfinite(numeric):
                raise ValueError()
            priority = int(numeric) if numeric.is_integer() else numeric
        except (TypeError, ValueError):
            raise ValueError('优先级必须是数字。')
        with UPLOAD_LOCK:
            row = query('SELECT * FROM tables WHERE id=?', (table_id,), one=True)
            if not row:
                return self.error('数据表不存在。', 404)
            if row['type'] != '优先级表':
                return self.error('该数据表不支持修改优先级。', 400)
            if not table_available(table_id):
                return self.error('数据表文件已丢失，请重新导入。', 404)
            order = order.strip()
            data_path = STORAGE/'tables'/table_id/'data.json'
            data = read_json(data_path)
            record = next((r for r in data.get('records', []) if str(r.get('制造单号', '')).strip() == order), None)
            if record is None:
                return self.error(f'未找到制造单号「{order}」。', 404)
            previous = record.get('优先级')
            record['优先级'] = priority
            synced = False
            if row['dataset_id'] and dataset_available(row['dataset_id']):
                try:
                    write_dataset_priority(row['dataset_id'], order, priority)
                    if child('validate', STORAGE/'datasets'/row['dataset_id']/'input.xlsx', STORAGE/'datasets'/row['dataset_id'], [], 45):
                        raise ValueError('优先级已写入数据集，但重新校验失败，请重新上传数据集。')
                    synced = True
                except Exception:
                    record['优先级'] = previous
                    data_path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding='utf-8')
                    raise
            data_path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding='utf-8')
            write('UPDATE tables SET updated_at=? WHERE id=?', (now(), table_id))
        return self.json(dict(status='ok', order=order, priority=priority, synced=synced))

    def create_job(self):
        payload = json.loads(self.body(8192))
        if not isinstance(payload,dict): raise ValueError('排产参数格式错误。')
        dataset_id=payload.get('dataset_id');strategy=payload.get('strategy','quick');station=payload.get('station','')
        if not isinstance(dataset_id,str) or not re.fullmatch('[a-f0-9]{32}',dataset_id): raise ValueError('请先选择数据集。')
        if strategy not in ['quick','balanced'] or not isinstance(station,str): raise ValueError('排产参数无效。')
        with JOB_LOCK:
            row=query('SELECT * FROM datasets WHERE id=? AND deleted_at IS NULL',(dataset_id,),one=True)
            if not row: return self.error('数据集不存在。',404)
            if not dataset_available(dataset_id): return self.error('数据集文件已丢失，请重新导入。',404)
            meta=public_dataset(row)
            if station and station not in meta['stations']: raise ValueError('工站不在当前数据集中。')
            if meta.get('format')=='sot23-shift-mes' and (station or strategy!='quick'):
                raise ValueError('按班产能版 MES 使用六工站连续排产，请选全部工站和快速生成。')
            if len(query("SELECT id FROM jobs WHERE status IN ('queued','running')"))>=8: return self.error('排产队列已满，请稍后再试。',429)
            job_id=uuid.uuid4().hex
            write('INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?)',(job_id,dataset_id,strategy,station,'queued',now(),None,None,None))
            POOL.submit(execute_job,job_id)
        self.json(query('SELECT * FROM jobs WHERE id=?',(job_id,),one=True),202)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8765);parser.add_argument('--storage',type=Path,default=STORAGE)
    args=parser.parse_args();globals()['STORAGE']=args.storage.resolve();STORAGE.mkdir(parents=True,exist_ok=True)
    (STORAGE/'logs').mkdir(exist_ok=True)
    handler=RotatingFileHandler(STORAGE/'logs'/'service.log',maxBytes=2_000_000,backupCount=3,encoding='utf-8')
    logging.basicConfig(level=logging.INFO,handlers=[handler],format='%(asctime)s %(levelname)s %(message)s')
    with db() as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS datasets (id TEXT PRIMARY KEY, filename TEXT, created_at TEXT, size INTEGER)')
        conn.execute('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, dataset_id TEXT, strategy TEXT, station TEXT, status TEXT, created_at TEXT, started_at TEXT, finished_at TEXT, error TEXT)')
        conn.execute('CREATE TABLE IF NOT EXISTS tables (id TEXT PRIMARY KEY, type TEXT, dataset_id TEXT, source TEXT, rows_count INTEGER, created_at TEXT, updated_at TEXT)')
        if 'deleted_at' not in {r['name'] for r in conn.execute('PRAGMA table_info(datasets)')}:
            conn.execute('ALTER TABLE datasets ADD COLUMN deleted_at TEXT')
        if 'filename' not in {r['name'] for r in conn.execute('PRAGMA table_info(tables)')}:
            conn.execute('ALTER TABLE tables ADD COLUMN filename TEXT')
        conn.execute("UPDATE jobs SET status='failed', finished_at=?, error='服务重启中断了排产，请重新提交。' WHERE status IN ('queued','running')",(now(),))
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    print(f'RTD 已启动：http://127.0.0.1:{args.port}',flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: server.server_close();POOL.shutdown(wait=True)

if __name__=='__main__':main()