"""Collect PyCryptodome runtime modules and raw native libraries, without tests.

Raw ``_raw_*.pyd`` libraries are loaded by Cryptodome's own loader rather than
Python's extension importer, so they must stay inside their package folders.
The standard PyInstaller hook uses the same layout. Distribution metadata and
its original licenses are retained by collect_all.
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_dynamic_libs


def runtime_module(name):
    return name != 'Cryptodome.SelfTest' and not name.startswith('Cryptodome.SelfTest.')


datas, binaries, hiddenimports = collect_all(
    'Cryptodome', include_py_files=False, filter_submodules=runtime_module,
    exclude_datas=['SelfTest', 'SelfTest/**', '**/SelfTest/**'])
# collect_dynamic_libs' default patterns omit Windows raw .pyd libraries.
binaries += collect_dynamic_libs('Cryptodome', search_patterns=['*.pyd'])
datas = [item for item in datas if 'selftest' not in {part.casefold() for part in Path(item[0]).parts}]
binaries = list(dict.fromkeys(binaries))
excludedimports = ['Cryptodome.SelfTest']
