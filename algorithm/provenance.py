"""生成输入文件和算法引擎的内容指纹，支持结果追溯与复现。"""

import hashlib
from importlib.metadata import version
from pathlib import Path
import platform


# 这些文件共同决定当前产品排程结果；顺序不影响最终引擎指纹。
ENGINE_FILES = (
    'data_contract.py',
    'product_data.py',
    'decoder.py',
    'scheduler_heuristic.py',
    'scheduler_sa.py',
    'objective.py',
    'metrics.py',
    'validation.py',
    'product_runner.py',
    'output.py',
    'provenance.py',
)

RUNTIME_PACKAGES = ('pandas', 'numpy', 'openpyxl', 'matplotlib')


def file_sha256(path):
    """流式计算文件 SHA-256，避免把较大 Excel 一次性读入内存。"""
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def engine_info():
    """返回算法文件指纹、汇总引擎指纹以及关键运行时版本。"""
    algorithm_directory = Path(__file__).resolve().parent
    file_hashes = {
        filename: file_sha256(algorithm_directory / filename)
        for filename in ENGINE_FILES
    }

    engine_digest = hashlib.sha256()
    for filename, digest in sorted(file_hashes.items()):
        engine_digest.update(f'{filename}:{digest}\n'.encode())

    return {
        'sha256': engine_digest.hexdigest(),
        'files': file_hashes,
        'python': platform.python_version(),
        'packages': {
            package_name: version(package_name)
            for package_name in RUNTIME_PACKAGES
        },
    }
