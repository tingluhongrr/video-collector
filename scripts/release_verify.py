"""Audit a frozen release and optionally exercise its isolated installer variant.

Only the isolated-test installer built by build_installer.py is installed. The
production AppId is observed by hash and is never written by this script.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import marshal
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath
from types import CodeType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_version import APP_VERSION, EXE_NAME
from build_installer import (ISOLATED_TEST_APP_ID, ISOLATED_TEST_APP_NAME, find_compiler,
                             isolated_build_directory, prepare_licenses)
from scripts.pe_dpi import audit_dpi_manifest
from scripts.source_path_audit import audit_source, personal_path_lines

PRODUCTION_APP_ID = '{84CD9AB9-343A-4794-99F2-2F035F9314EA}'
OFFICIAL_REFERENCES = {
    'appid': 'https://jrsoftware.org/ishelp/topic_setup_appid.htm',
    'setup_flags': 'https://jrsoftware.org/ishelp/topic_setupcmdline.htm',
    'uninstall_flags': 'https://jrsoftware.org/ishelp/topic_uninstcmdline.htm',
}
REQUIRED_FILES = {
    'assets/video-collector.ico', 'assets/video-collector-window.png', 'base_library.zip',
    '_tkinter.pyd', '_tcl_data/init.tcl', '_tk_data/tk.tcl', 'certifi/cacert.pem',
    'Cryptodome/Cipher/_raw_aes.pyd', 'runtime/node.exe',
    'yt_dlp_ejs/yt/solver/core.min.js', 'yt_dlp_ejs/yt/solver/lib.min.js',
}
REQUIRED_MODULES = {
    'localization', 'translations', 'qt_documents', 'qt_data', 'data_usage',
    'download_checks', 'qt_preflight',
    'qt_floating', 'qt_media_tools', 'qt_presets', 'media_tools', 'download_presets',
    'app_version', 'collector', 'dpi_awareness', 'gui', 'workspace_ui', 'site_config',
    'qt_app', 'qt_shell', 'qt_appearance', 'qt_window_state', 'qt_collection',
    'qt_workflow', 'qt_history', 'qt_settings', 'qt_progress', 'qt_transfer',
    'batch_workflow', 'preview_workflow', 'qt_clipboard', 'qt_monitor', 'download_plan',
    'queue_store', 'live_queue', 'sqlite3',
    'preview_tasks', 'cover_cache', 'media_downloader', 'segmented_downloader', 'media_validation',
    'download_targets', 'path_manager', 'migration',
    'bilibili_extractor', 'douyin_extractor', 'youtube_auth', 'cookie_validation',
    'yt_dlp', 'yt_dlp_ejs', 'certifi', 'Cryptodome.Cipher.AES', 'requests',
    'PIL.Image', 'tkinter', 'imageio_ffmpeg', 'websockets',
}


QT_FILES = {
    'PySide6/Qt6Core.dll', 'PySide6/Qt6Gui.dll', 'PySide6/Qt6Widgets.dll',
    'PySide6/QtCore.pyd', 'PySide6/QtGui.pyd', 'PySide6/QtWidgets.pyd',
    'PySide6/plugins/platforms/qwindows.dll', 'licenses/Qt-NOTICE.txt',
    'licenses/Qt-LGPL-3.0-only.txt', 'licenses/Qt-GPL-3.0-only.txt',
}


def runtime_files(executable):
    root = Path(executable).parent / '_internal'
    if not root.is_dir() or root.is_symlink() or root.resolve().parent != root.parent.resolve():
        raise ValueError('程序缺少独立 Qt 运行库目录。')
    files = {}
    for path in root.rglob('*'):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError('运行库目录包含链接或越界路径。')
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path
    return files


def runtime_manifest(executable):
    return {name: sha256(path) for name, path in runtime_files(executable).items()}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def inside(path, root):
    """Resolve junctions before accepting a target inside the test directory."""
    value, boundary = Path(path).resolve(), Path(root).resolve()
    if value == boundary or not value.is_relative_to(boundary):
        raise ValueError(f'验证目标必须位于指定测试目录内：{value}')
    return value


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def forbidden_member(name):
    parts = name.replace('\\', '/').casefold().split('/')
    filename = parts[-1]
    return (bool(PureWindowsPath(name).anchor) or '..' in parts
            or filename in {'settings.json', 'history-hidden.json', 'archive.txt', 'metadata.json', '.env', 'cli.log'}
            or any(part in {'.venv', 'node_modules', 'cookies', '.cache', '.vc-range',
                            '.test-output', '.test-tmp', 'reports'} for part in parts)
            or filename.endswith(('.cookies.txt', '.part', '.mp4', '.mkv', '.webm', '.log'))
            or filename.startswith(('test_', 'download-queue.sqlite3')))


def pe_versions(executable):
    import pefile
    with pefile.PE(str(executable), fast_load=True) as image:
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
        fixed = image.VS_FIXEDFILEINFO[0]
        version = (fixed.FileVersionMS >> 16, fixed.FileVersionMS & 0xffff,
                   fixed.FileVersionLS >> 16, fixed.FileVersionLS & 0xffff)
        product_version = (fixed.ProductVersionMS >> 16, fixed.ProductVersionMS & 0xffff,
                           fixed.ProductVersionLS >> 16, fixed.ProductVersionLS & 0xffff)
    return version, product_version


def missing_bundle_files(members):
    paths = {name.casefold() for name in members}
    missing = [name for name in REQUIRED_FILES if name.casefold() not in paths]
    for label, pattern in (
        ('FFmpeg', r'imageio_ffmpeg/binaries/ffmpeg-[^/]+\.exe'),
        ('Python DLL', r'python3[0-9]+t?\.dll'),
        ('Tcl DLL', r'tcl[0-9]+t?\.dll'),
        ('Tk DLL', r'tk[0-9]+t?\.dll'),
    ):
        if not any(re.fullmatch(pattern, path) for path in paths):
            missing.append(label)
    for distribution in ('yt_dlp', 'yt_dlp_ejs'):
        prefix = distribution + '-'
        suffix = '/licenses/license'
        licenses = [name for name in paths if name.startswith(prefix) and name.endswith('.dist-info' + suffix)]
        if len(licenses) != 1 or licenses[0].removesuffix(suffix) + '/metadata' not in paths:
            missing.append(f'{distribution}: license and version metadata')
    return sorted(missing)


def code_path_violations(module, code):
    """Report locations without revealing the potentially private path."""
    def contains_path(value):
        if isinstance(value, bytes):
            value = value.decode('utf-8', errors='replace')
        if isinstance(value, str):
            return next(personal_path_lines(value), None) is not None
        if isinstance(value, (tuple, frozenset)):
            return any(contains_path(element) for element in value)
        return False

    pending = [code]
    while pending:
        current = pending.pop()
        location = {'module': module, 'function': current.co_name, 'line': current.co_firstlineno}
        if PureWindowsPath(current.co_filename).anchor:
            yield {**location, 'kind': 'absolute_code_filename'}
        if any(contains_path(constant) for constant in current.co_consts):
            yield {**location, 'kind': 'personal_path_constant'}
        pending.extend(constant for constant in current.co_consts if isinstance(constant, CodeType))


def audit_archive(executable):
    from PyInstaller.archive.readers import CArchiveReader
    executable = Path(executable).resolve()
    version, product_version = pe_versions(executable)
    bundle = CArchiveReader(str(executable))
    members = [name.replace('\\', '/') for name in bundle.toc]
    files = runtime_files(executable)
    members.extend(files)
    missing_files = missing_bundle_files(members)
    missing_files.extend(sorted(QT_FILES - set(files)))
    if 'PYZ.pyz' not in bundle.toc:
        missing_files.append('PYZ.pyz')
    if 'app_entry' not in bundle.toc or bundle.toc['app_entry'][-1] != 's':
        missing_files.append('app_entry (compiled entry point)')
    pyz = bundle.open_embedded_archive('PYZ.pyz') if 'PYZ.pyz' in bundle.toc else None
    modules = set(pyz.toc) if pyz else set()
    forbidden = sorted(name for name in members if forbidden_member(name))
    forbidden += [f'PYZ:{name}' for name in sorted(modules) if forbidden_member(name.replace('.', '/') + '.py')]
    missing_modules = sorted(REQUIRED_MODULES - modules)
    project_names = sorted(modules & {path.stem for path in ROOT.glob('*.py')})
    violations = [violation for name in project_names for violation in code_path_violations(name, pyz.extract(name))]
    if 'app_entry (compiled entry point)' not in missing_files:
        project_names.append('app_entry')
        violations.extend(code_path_violations('app_entry', marshal.loads(bundle.extract('app_entry'))))
    manifest = audit_dpi_manifest(executable)
    ffmpeg = [name for name in members if name.lower().startswith('imageio_ffmpeg/binaries/ffmpeg-')
              and name.lower().endswith('.exe')]
    node = [name for name in members if name.lower() == 'runtime/node.exe']
    expected = (*map(int, APP_VERSION.split('.')), 0)
    return {'filename': str(executable), 'size': executable.stat().st_size, 'sha256': sha256(executable),
            'windows_file_version': version, 'windows_product_version': product_version,
            'archive_entries': len(members), 'external_runtime_files': len(files), 'forbidden_personal_data': forbidden,
            'bundled_ffmpeg': ffmpeg, 'bundled_node': node,
            'dpi_manifest': manifest, 'compiled_module_entries': len(modules),
            'missing_bundle_files': missing_files, 'missing_compiled_modules': missing_modules,
            'project_code_checked': project_names, 'compiled_path_violations': violations,
            'ok': (version == product_version == expected and manifest['ok']
                   and not (forbidden or missing_files or missing_modules or violations))}


def clean_environment(directory):
    env = os.environ.copy()
    windows = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    env['PATH'] = os.pathsep.join((str(windows / 'System32'), str(windows)))
    env['TEMP'] = env['TMP'] = str(directory)
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    for key in list(env):
        if key.casefold() in {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}:
            env.pop(key)
    env['NO_PROXY'] = '127.0.0.1,localhost'
    return env


def run_process(command, directory, env, timeout=180):
    """Reap only the process tree started by this verification command."""
    started = time.monotonic()
    process = subprocess.Popen([str(item) for item in command], cwd=directory, env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if os.name == 'nt':
            subprocess.run([str(Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'taskkill.exe'),
                            '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                           timeout=15, check=False)
        else:
            process.kill()
        if process.poll() is None:
            process.kill()
        try:
            stdout, stderr = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stdout = stderr = b''
        return {'exit_code': process.returncode, 'timed_out': True,
                'seconds': round(time.monotonic() - started, 3)}
    return {'exit_code': process.returncode, 'timed_out': False,
            'seconds': round(time.monotonic() - started, 3),
            'stdout_tail': stdout.decode('utf-8', errors='replace')[-1500:],
            'stderr_tail': stderr.decode('utf-8', errors='replace')[-1500:]}


def diagnostics(executable, directory):
    directory.mkdir(parents=True, exist_ok=False)
    temp = inside(directory / 'temp', directory)
    temp.mkdir()
    env = clean_environment(temp)
    results = []
    for flag, name in [('--self-test', 'self'), ('--integration-test', 'integration'),
                       ('--encoding-test', 'encoding'), ('--preview-test', 'preview'), ('--auth-test', 'auth')]:
        destination = directory
        if name in {'preview', 'auth'}:
            destination = inside(directory / name, directory)
            destination.mkdir()
        report = inside(destination / f'{name}.json', directory)
        execution = run_process([executable, flag, report], directory, env)
        data = json.loads(report.read_text(encoding='utf-8')) if report.is_file() else {}
        results.append({'diagnostic': name, **execution, 'report': str(report), 'result': data,
                        'ok': execution['exit_code'] == 0 and not execution['timed_out'] and data.get('ok') is True})
    return {'executions': results, 'ok': all(item['ok'] for item in results)}


def registry_snapshot(app_id):
    import winreg
    snapshots = {}
    key_name = rf'Software\Microsoft\Windows\CurrentVersion\Uninstall\{app_id}_is1'
    for hive_name, hive in [('HKCU', winreg.HKEY_CURRENT_USER), ('HKLM', winreg.HKEY_LOCAL_MACHINE)]:
        for bits, view in [(64, winreg.KEY_WOW64_64KEY), (32, winreg.KEY_WOW64_32KEY)]:
            label = f'{hive_name}-{bits}'
            try:
                with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                    values = []
                    for index in range(winreg.QueryInfoKey(key)[1]):
                        values.append(winreg.EnumValue(key, index))
                    digest = hashlib.sha256(repr(sorted(values)).encode('utf-8')).hexdigest()
                    snapshots[label] = {'exists': True, 'sha256': digest}
            except FileNotFoundError:
                snapshots[label] = {'exists': False}
    return snapshots


def verify_installer_manifest(installer):
    installer = inside(installer, isolated_build_directory())
    manifest = json.loads((isolated_build_directory() / 'isolated-installer-build.json').read_text(encoding='utf-8'))
    expected_name = f'VideoCollector-Setup-v{APP_VERSION}-IsolatedTest.exe'
    if (installer.name != expected_name or Path(manifest['installer']).resolve() != installer
            or manifest['app_id'] != ISOLATED_TEST_APP_ID or manifest['version'] != APP_VERSION
            or manifest['sha256'] != sha256(installer)
            or any(manifest.get(key) is not False for key in ('shortcuts', 'launch_after_install', 'close_applications'))):
        raise ValueError('拒绝运行未通过独立 AppId 与文件哈希验证的安装器。')
    return installer


def compile_previous_installer(executable, directory):
    """Wrap unchanged older EXE bytes with the isolated installer identity."""
    executable = Path(executable).resolve(strict=True)
    version, product = pe_versions(executable)
    from app_version import WINDOWS_VERSION

    if not ((1, 2, 0, 0) <= version < WINDOWS_VERSION and product == version and version[3] == 0):
        raise ValueError('升级基线需要 1.2.0 起且低于当前 Windows 版本的旧 EXE。')
    label = '.'.join(map(str, version[:3]))
    original_hash = sha256(executable)
    runtime = {}
    if (executable.parent / '_internal').is_dir():
        runtime = runtime_files(executable)
        if any(forbidden_member(name) for name in runtime):
            raise ValueError('旧运行库目录包含个人数据或不安全的路径。')
    directory = inside(directory, isolated_build_directory())
    directory.mkdir(parents=True, exist_ok=False)
    stage = inside(directory / 'payload', directory)
    stage.mkdir()
    # The validation harness reuses the current wizard, with the earlier runtime unchanged.
    prepare_licenses(executable, stage)
    for agreement in (stage / 'documents').glob('*/agreement.txt'):
        text = agreement.read_text(encoding='utf-8-sig')
        agreement.write_text(text.replace(f'v{APP_VERSION}', f'v{label}', 1), encoding='utf-8-sig')
    shutil.copyfile(stage / 'documents' / 'zh-CN' / 'agreement.txt', stage / '安装协议.txt')
    compiler = find_compiler()
    if compiler is None:
        raise RuntimeError('隔离升级基线缺少 Inno Setup 编译器。')
    target = directory / f'VideoCollector-Baseline-v{label}-IsolatedTest.exe'
    command = [str(compiler), f'/DAppVersion={label}', f'/DSourceExe={executable}',
               f'/DProjectDir={ROOT}', f'/DPayloadDir={stage}', '/DValidationBuild=1',
               '/DInstallerAppId={' + ISOLATED_TEST_APP_ID, f'/DInstallerName={ISOLATED_TEST_APP_NAME}',
               f'/DInstallerOutputDir={directory}', f'/DInstallerOutputName={target.stem}',
               f'/DValidationInstallDir={directory / "installed"}']
    if runtime:
        command.append(f'/DRuntimeDir={executable.parent / "_internal"}')
    command.append(str(ROOT / 'installer' / 'video_collector.iss'))
    with (directory / 'compile.log').open('w', encoding='utf-8') as log:
        subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True,
                       timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if sha256(executable) != original_hash:
        raise RuntimeError('旧版本 EXE 在验证过程中发生改变。')
    return {'installer': str(target), 'installer_sha256': sha256(target),
            'source_exe': str(executable), 'source_sha256': original_hash, 'windows_version': version,
            'external_runtime_files': len(runtime)}


def install_cycle(installer, executable, directory, previous_exe=None):
    installer = verify_installer_manifest(installer)
    production_before = registry_snapshot(PRODUCTION_APP_ID)
    if any(item['exists'] for item in registry_snapshot(ISOLATED_TEST_APP_ID).values()):
        raise RuntimeError('隔离测试 AppId 已存在，拒绝覆盖之前的验证安装。')
    directory.mkdir(parents=True, exist_ok=False)
    installed = inside(directory / 'installed', directory)
    temp = inside(directory / 'temp', directory)
    temp.mkdir()
    env = clean_environment(temp)
    result = {'installer_variant': 'isolated AppId; no shortcuts/autorun/closing applications',
              'production_installer_executed': False, 'installed_directory': str(installed), 'ok': False}
    sentinels = {}
    command = [installer, '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-',
               '/NOCLOSEAPPLICATIONS', '/NORESTARTAPPLICATIONS', f'/DIR={installed}', '/TASKS=']
    try:
        first_command = command
        expected_initial = executable
        if previous_exe is not None:
            result['previous_baseline'] = compile_previous_installer(previous_exe, directory / 'previous-build')
            first_command = [result['previous_baseline']['installer'], *command[1:]]
            expected_initial = previous_exe
        first = run_process([*first_command, '/LANG=chinesetrad', f'/LOG={directory / "install.log"}'], directory, env)
        result['install'] = first
        installed_exe = inside(installed / 'VideoCollector.exe', directory)
        if first['exit_code'] != 0 or first['timed_out'] or not installed_exe.is_file():
            raise RuntimeError('隔离安装失败。')
        result['initial_exe_matches_payload'] = sha256(installed_exe) == sha256(expected_initial)
        result['initial_windows_version'] = pe_versions(installed_exe)[0]
        if not result['initial_exe_matches_payload']:
            raise RuntimeError('首次安装后的 EXE 与待验证载荷不一致。')
        if (expected_initial.parent / '_internal').is_dir():
            result['initial_runtime_matches_payload'] = runtime_manifest(installed_exe) == runtime_manifest(expected_initial)
            if not result['initial_runtime_matches_payload']:
                raise RuntimeError('首次安装后的运行库与待验证载荷不一致。')
        language_file = installed / 'ui-language.txt'
        result['initial_language'] = language_file.read_text(encoding='ascii').strip()
        synthetic = {
            'test-downloads/VideoCollector_Data/config/download-queue.sqlite3': 'synthetic queue file sentinel',
            'test-downloads/VideoCollector_Data/config/settings.json': '{"ui_language":"zh-CN"}',
            'test-downloads/VideoCollector_Data/cache/transfers/sample/media.mp4.part': 'synthetic resume bytes',
            'settings.json': json.dumps({'theme': 'dark', 'output_directory': str(installed / 'test-downloads'),
                                          'segment_workers': 4}),
            'history-hidden.json': '[]',
            'cookies/synthetic.cookies.txt': '# synthetic test data only; no user session\n',
            'test-downloads/archive.txt': 'youtube synthetic_video\n',
            'test-downloads/reports/synthetic.json': '{"mode":"download","items":[]}',
            'test-downloads/synthetic/metadata.json': '{"title":"synthetic legacy-layout sentinel"}',
            'test-downloads/synthetic/sentinel.mp4': 'synthetic nested video sentinel',
            'test-downloads/flat-sentinel.mp4': 'synthetic flat video sentinel',
            'test-downloads/metadata/flat-sentinel.json': '{"title":"synthetic flat-layout sentinel"}',
        }
        for relative, data in synthetic.items():
            target = inside(installed / relative, directory)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data, encoding='utf-8')
            sentinels[relative] = sha256(target)
        second = run_process([*command, '/LANG=english', f'/LOG={directory / "upgrade.log"}'], directory, env)
        result['upgraded_language'] = language_file.read_text(encoding='ascii').strip()
        documents = Path(executable).parent / 'documents'
        files = [file for file in documents.rglob('*.txt') if file.is_file()]
        result['documents_match'] = len(files) >= 21 and all(
            sha256(file) == sha256(installed / 'documents' / file.relative_to(documents)) for file in files)
        result['upgrade_from_previous' if previous_exe is not None else 'reinstall_same_version'] = second
        result['data_preserved_after_reinstall'] = all(sha256(installed / name) == digest for name, digest in sentinels.items())
        result['installed_exe_matches_release'] = sha256(installed_exe) == sha256(executable)
        result['upgraded_windows_version'] = pe_versions(installed_exe)[0]
        if second['exit_code'] != 0 or second['timed_out'] or not result['data_preserved_after_reinstall']:
            raise RuntimeError('覆盖安装未完整保留合成数据。')
        result['installed_runtime_matches_release'] = runtime_manifest(installed_exe) == runtime_manifest(executable)
        if not (result['installed_exe_matches_release'] and result['installed_runtime_matches_release']):
            raise RuntimeError('升级后的程序与最终发行目录不一致。')
        result['installed_diagnostics'] = diagnostics(installed_exe, directory / 'installed-diagnostics')
    except Exception as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        uninstallers = sorted(installed.glob('unins*.exe')) if installed.is_dir() else []
        if len(uninstallers) == 1:
            uninstaller = inside(uninstallers[0], directory)
            result['uninstall'] = run_process([uninstaller, '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'], directory, env)
            # Inno may finish removing its self-copied uninstaller shortly after exit.
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and (installed / 'VideoCollector.exe').exists():
                time.sleep(0.1)
        result['data_preserved_after_uninstall'] = bool(sentinels) and all(
            (installed / name).is_file() and sha256(installed / name) == digest for name, digest in sentinels.items())
        result['program_removed'] = (not (installed / 'VideoCollector.exe').exists()
                                     and not any(path.is_file() for path in (installed / '_internal').rglob('*')))
        result['isolated_registry_removed'] = not any(item['exists'] for item in registry_snapshot(ISOLATED_TEST_APP_ID).values())
        result['production_registry_unchanged'] = registry_snapshot(PRODUCTION_APP_ID) == production_before
        result['synthetic_file_hashes'] = sentinels
    result['ok'] = (not result.get('error') and result.get('initial_exe_matches_payload') and result.get('installed_exe_matches_release')
                    and result.get('installed_runtime_matches_release') and result.get('documents_match')
                    and result.get('initial_language') == 'zh-TW' and result.get('upgraded_language') == 'en'
                    and result.get('installed_diagnostics', {}).get('ok')
                    and result.get('data_preserved_after_reinstall') and result['data_preserved_after_uninstall']
                    and result['program_removed'] and result['isolated_registry_removed']
                    and result['production_registry_unchanged'] and result.get('uninstall', {}).get('exit_code') == 0)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe', type=Path, default=ROOT / 'dist' / EXE_NAME / f'{EXE_NAME}.exe')
    parser.add_argument('--output', type=Path, default=isolated_build_directory() / 'verification')
    parser.add_argument('--archive-only', action='store_true', help='检查源码与冻结包，无需运行 EXE')
    parser.add_argument('--installer', type=Path, help='Optional IsolatedTest installer; runs install/reinstall/uninstall')
    parser.add_argument('--previous-exe', type=Path, help='Unmodified older EXE with its original runtime directory, if present')
    args = parser.parse_args()
    if args.previous_exe and not args.installer:
        parser.error('--previous-exe requires --installer')
    if args.archive_only and args.installer:
        parser.error('--archive-only cannot be combined with --installer')
    output = inside(args.output, isolated_build_directory())
    output.mkdir(parents=True, exist_ok=False)
    result = {'version': APP_VERSION, 'official_references': OFFICIAL_REFERENCES, 'ok': False}
    try:
        result['source_audit'] = audit_source()
        if not result['source_audit']['ok']:
            raise RuntimeError('发行源码包含个人路径或未检查到源码，停止运行。')
        executable = args.exe.resolve(strict=True)
        result['archive_audit'] = audit_archive(executable)
        if not result['archive_audit']['ok']:
            raise RuntimeError('发行包版本、内嵌 DPI 清单、资源或个人内容审计失败，停止运行。')
        if args.archive_only:
            result['ok'] = True
        else:
            standalone = inside(output / 'standalone', output)
            standalone.mkdir()
            copy = inside(standalone / executable.name, output)
            shutil.copyfile(executable, copy)
            for folder in ('_internal', 'documents', 'licenses'):
                source = executable.parent / folder
                if source.resolve() != source or any(p.resolve() != p for p in source.rglob('*')):
                    raise ValueError('验证副本不能使用指向其他位置的目录或文件。')
                shutil.copytree(source, standalone / folder)
            for name in ('LICENSE.txt', '安装协议.txt', '免责声明.txt', '隐私说明.txt', '使用说明.txt', '第三方许可说明.txt'):
                source = executable.parent / name
                if source.resolve() != source:
                    raise ValueError('文档目录包含指向其他位置的链接。')
                shutil.copyfile(source, standalone / name)
            result['standalone_sha256'] = sha256(copy)
            result['diagnostics'] = diagnostics(copy, output / 'diagnostics')
            if args.installer:
                result['installation'] = install_cycle(args.installer, executable, output / 'installation', args.previous_exe)
            result['ok'] = result['diagnostics']['ok'] and result.get('installation', {'ok': True})['ok']
    except Exception as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
    write_json(output / 'release-verification.json', result)
    print(json.dumps({'ok': result['ok'], 'report': str(output / 'release-verification.json')}, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
