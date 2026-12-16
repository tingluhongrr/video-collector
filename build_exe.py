"""用项目 .venv 构建含独立 Qt 运行库的 Windows 程序。"""
import os
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
from collector import find_node
from app_version import APP_NAME, APP_VERSION, EXE_NAME, WINDOWS_VERSION
from scripts.pe_dpi import audit_dpi_manifest


def main():
    if sys.prefix == sys.base_prefix:
        raise SystemExit('请先运行 install.bat，并使用项目 .venv 构建。')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--name', default=EXE_NAME, help='生成的 EXE 文件名（默认包含应用版本号）')
    parser.add_argument('--dist-dir', type=Path, default=ROOT / 'dist', help='EXE 输出目录')
    args = parser.parse_args()
    name = args.name
    if (not name or name.startswith('.') or name.endswith('.')
            or any(char not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.' for char in name)
            or name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL',
                                              *(f'COM{i}' for i in range(1, 10)),
                                              *(f'LPT{i}' for i in range(1, 10))}):
        raise SystemExit('EXE 名称只能包含英文字母、数字、点、连字符和下划线，不能以点开头或结尾，也不能使用 Windows 保留名称。')
    node = find_node()
    if not node:
        raise SystemExit('构建需要 Node.js，请安装并添加到 PATH。')
    build = ROOT / 'build'
    build.mkdir(exist_ok=True)
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo)
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=WINDOWS_VERSION, prodvers=WINDOWS_VERSION),
        kids=[StringFileInfo([StringTable('080404B0', [
            StringStruct('FileDescription', APP_NAME), StringStruct('FileVersion', APP_VERSION),
            StringStruct('InternalName', 'VideoCollector'), StringStruct('OriginalFilename', f'{name}.exe'),
            StringStruct('ProductName', APP_NAME), StringStruct('ProductVersion', APP_VERSION),
        ])]), VarFileInfo([VarStruct('Translation', [2052, 1200])])])
    version_file = build / 'version_info.txt'
    version_file.write_text(str(version_info), encoding='utf-8')
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT)
    env['PYINSTALLER_CONFIG_DIR'] = str(build / 'pyinstaller-cache')
    destination = args.dist_dir.resolve()
    notices = ['Qt-NOTICE.txt', 'Qt-LGPL-3.0-only.txt', 'Qt-GPL-3.0-only.txt']
    license_args = [part for notice in notices for part in
                    ('--add-data', f'{ROOT / "licenses" / notice};licenses')]
    command = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onedir', '--windowed',
               '--name', name, '--version-file', str(version_file), '--distpath', str(destination),
               '--manifest', str(ROOT / 'installer' / 'video_collector.manifest'),
               '--workpath', str(build / 'work'), '--specpath', str(build),
               '--additional-hooks-dir', str(ROOT / 'build_hooks'),
               '--paths', str(ROOT), '--add-binary', f'{node};runtime',
               '--icon', str(ROOT / 'assets' / 'video-collector.ico'),
               '--add-data', f'{ROOT / "assets" / "video-collector.ico"};assets',
               '--add-data', f'{ROOT / "assets" / "video-collector-window.png"};assets',
               '--collect-all', 'yt_dlp', '--collect-all', 'yt_dlp_ejs',
               '--collect-all', 'imageio_ffmpeg', '--hidden-import', 'Cryptodome',
               '--collect-data', 'certifi', '--copy-metadata', 'certifi', '--collect-all', 'websockets',
               '--hidden-import', 'brotli', '--noupx',
               '--exclude-module', 'IPython', '--exclude-module', 'matplotlib',
               '--exclude-module', 'numpy', '--exclude-module', 'pandas',
               '--exclude-module', 'pytest', '--exclude-module', 'unittest',
               '--exclude-module', 'Cryptodome.SelfTest', '--exclude-module', 'certifi.tests',
               *license_args, str(ROOT / 'app_entry.py')]
    if os.name == 'nt' and len(subprocess.list2cmdline(command)) >= 32767:
        raise SystemExit('构建命令超过 Windows 命令行长度限制，请使用构建 hook 收集额外组件。')
    subprocess.run(command, env=env, cwd=ROOT, check=True)
    executable = destination / name / f'{name}.exe'
    if not audit_dpi_manifest(executable)['ok']:
        raise SystemExit('生成的 EXE 缺少有效的 Windows DPI 清单。')
    from build_installer import prepare_licenses
    prepare_licenses(executable, executable.parent)
    print(executable)


if __name__ == '__main__':
    main()
