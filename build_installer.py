"""将当前版本的 Windows 程序目录制作为三语 Windows 安装程序。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from email.parser import Parser
from pathlib import Path

from app_version import APP_VERSION, EXE_NAME
from scripts.pe_dpi import audit_dpi_manifest

ROOT = Path(__file__).resolve().parent
ISOLATED_TEST_APP_ID = '{59176785-5A22-4D09-AEB8-A37DD390DF19}'
ISOLATED_TEST_APP_NAME = '视频采集器（隔离验证）'


def isolated_build_directory():
    directory = ROOT / '.test-output' / f'release-v{APP_VERSION}'
    if not directory.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError('隔离构建目录不可通过链接指向项目目录外。')
    return directory


def prepare_licenses(source, stage):
    """从实际待分发的 EXE 读取上游原文，避免与本机已更新的依赖混淆。"""
    from PyInstaller.archive.readers import CArchiveReader
    bundle = CArchiveReader(str(source))
    members = {name.replace('\\', '/'): name for name in bundle.toc}
    runtime_dir = Path(source).parent / '_internal'

    def read_bundled(name):
        if members.get(name) is not None:
            return bundle.extract(members[name])
        return (runtime_dir / name).read_bytes()

    if runtime_dir.is_dir():
        members.update({file.relative_to(runtime_dir).as_posix(): None
                        for file in runtime_dir.rglob('*') if file.is_file()
                        and file.relative_to(runtime_dir).as_posix() not in members})
    license_dir = stage / 'licenses'
    license_dir.mkdir(exist_ok=True)
    sections = []
    for distribution, project in [('yt_dlp', 'yt-dlp'), ('yt_dlp_ejs', 'yt-dlp-ejs')]:
        candidates = [name for name in members if name.startswith(distribution + '-')
                      and name.endswith('.dist-info/licenses/LICENSE')]
        if len(candidates) != 1:
            raise SystemExit(f'EXE 内的 {project} 原始许可缺失或不唯一，请重新构建 EXE。')
        license_member = candidates[0]
        original = read_bundled(license_member)
        (license_dir / f'{project}-LICENSE.txt').write_bytes(original)
        metadata_member = license_member.rsplit('/licenses/LICENSE', 1)[0] + '/METADATA'
        metadata = Parser().parsestr(read_bundled(metadata_member).decode('utf-8'))
        heading = f"{project} {metadata['Version']}（上游原始许可与免责声明）"
        sections.append(heading + '\nhttps://github.com/yt-dlp/' + project + '\n\n'
                        + original.decode('utf-8').strip())
    if runtime_dir.is_dir():
        for name in ('Qt-NOTICE.txt', 'Qt-LGPL-3.0-only.txt', 'Qt-GPL-3.0-only.txt'):
            (license_dir / name).write_bytes(read_bundled(f'licenses/{name}'))
        sections.append(read_bundled('licenses/Qt-NOTICE.txt').decode('utf-8-sig').strip())
    shutil.copyfile(ROOT / 'licenses' / 'PROJECT-LEGACY-MIT.txt', license_dir / 'PROJECT-LEGACY-MIT.txt')
    notice = ('第三方许可说明\n\n'
              '下列原文直接取自本次待安装 EXE 的内置组件。上游许可独立适用，不受本项目新增的非商业使用许可限制。\n'
              'yt-dlp 的 Unlicense 允许商用；其原文中的无担保和责任限制也保留。本项目不代表上游项目作出任何额外担保。\n'
              '这些条目不是其他组件许可证的替代；其余第三方组件仍须依各自许可使用。\n\n'
              + '\n\n----------------------------------------\n\n'.join(sections))
    prepare_documents(stage, sections, notice)


def prepare_documents(stage, sections, notice):
    """Generate the same readable documents for setup, the app and the portable ZIP."""
    originals = {'license': ROOT / 'LICENSE', 'guide': ROOT / 'installer/使用说明.txt',
                 'notice': ROOT / 'installer/免责声明.txt', 'privacy': ROOT / 'installer/隐私说明.txt'}
    for language, heading, third_party in (
        ('zh-CN', '视频采集器安装协议', '第三方许可说明'),
        ('zh-TW', '影片擷取器安裝協議', '第三方授權說明'),
        ('en', 'VideoCollector setup agreement', 'Third-party notices'),
    ):
        src = ROOT / 'installer' / language
        folder = stage / 'documents' / language
        folder.mkdir(parents=True, exist_ok=True)
        parts = {}
        for name, path in originals.items():
            if language != 'zh-CN':
                path = src / f'{name}.txt'
            parts[name] = path.read_text(encoding='utf-8-sig').strip()
        third = notice
        if language != 'zh-CN':
            explanation = ('第三方元件各自適用原始授權。下列上游條款保留原文。'
                           if language == 'zh-TW' else
                           'Each third-party license applies independently. The noncommercial restriction '
                           'on VideoCollector does not change those rights.')
            appendix = [s.replace('（上游原始许可与免责声明）', '') for s in sections]
            third = '\n\n'.join([third_party, explanation, *appendix])
        parts['third-party'] = third
        parts['agreement'] = '\n\n'.join([f'{heading} v{APP_VERSION}', parts['notice'], parts['license'],
                                          parts['privacy'], third])
        for name, body in parts.items():
            (folder / f'{name}.txt').write_text(body + '\n', encoding='utf-8-sig')
        (folder / 'language.txt').write_text(language, encoding='ascii')
    for source, name in [('license', 'LICENSE'), ('agreement', '安装协议'), ('guide', '使用说明'),
                         ('privacy', '隐私说明'), ('notice', '免责声明'), ('third-party', '第三方许可说明')]:
        shutil.copyfile(stage / 'documents' / 'zh-CN' / (source + '.txt'), stage / (name + '.txt'))


def find_compiler(explicit=None):
    if explicit:
        compiler = Path(explicit)
        if not compiler.is_file():
            raise SystemExit('指定的 Inno Setup 编译器不存在。')
        return compiler.resolve()
    candidates = [ROOT / '.tools' / 'InnoSetup7' / 'ISCC.exe']
    if executable := shutil.which('ISCC.exe'):
        candidates.append(Path(executable))
    bases = [os.environ.get('ProgramFiles'), os.environ.get('ProgramFiles(x86)')]
    if local := os.environ.get('LOCALAPPDATA'):
        bases.append(str(Path(local) / 'Programs'))
    for version in (7, 6):
        candidates.extend(Path(base) / f'Inno Setup {version}' / 'ISCC.exe' for base in bases if base)
    return next((path for path in candidates if path.is_file()
                 and all((path.parent / name).is_file() for name in
                         ('Default.isl', 'Languages/ChineseSimplified.isl', 'Languages/ChineseTraditional.isl'))), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--skip-exe', action='store_true', help='使用 dist 中已构建的当前版本 EXE')
    parser.add_argument('--source-exe', type=Path, help='使用指定的已构建 EXE，无需重新构建')
    parser.add_argument('--output-dir', type=Path, help='正式安装包的输出目录')
    parser.add_argument('--iscc', help='手动指定 ISCC.exe 的完整路径')
    parser.add_argument('--isolated-test', action='store_true',
                        help='生成独立 AppId、无快捷方式的安装验证包，不覆盖正式安装记录')
    args = parser.parse_args()
    if args.isolated_test and args.output_dir:
        parser.error('--isolated-test 使用固定的验证目录，不能同时指定 --output-dir。')
    if os.name != 'nt':
        raise SystemExit('安装程序需要在 Windows 上构建。')
    compiler = find_compiler(args.iscc)
    if compiler is None:
        raise SystemExit('缺少 Inno Setup。请先从 https://jrsoftware.org/isdl.php 安装 Inno Setup 7，或使用 --iscc 指定编译器路径。')
    output_dir = args.output_dir.resolve() if args.output_dir else ROOT / 'dist'
    if args.source_exe:
        source = args.source_exe.resolve()
    else:
        source_dir = ROOT / 'dist' if args.skip_exe else output_dir
        if not args.skip_exe:
            subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'build_exe.py'),
                            '--dist-dir', str(source_dir)], cwd=ROOT, check=True)
        source = source_dir / EXE_NAME / f'{EXE_NAME}.exe'
    if not source.is_file():
        raise SystemExit(f'未找到当前版本的程序：{source}。请先构建 EXE。')
    runtime_dir = source.parent / '_internal'
    from scripts.release_verify import audit_archive
    if not runtime_dir.is_dir() or not audit_archive(source)['ok']:
        raise SystemExit('待安装程序目录未通过资源和个人数据审计，请重新构建。')
    # 读取实际 EXE 的版本资源，避免把旧程序标成新版本安装包。
    import pefile
    with pefile.PE(str(source), fast_load=True) as image:
        image.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
        fixed = image.VS_FIXEDFILEINFO[0]
        actual = (fixed.FileVersionMS >> 16, fixed.FileVersionMS & 0xffff,
                  fixed.FileVersionLS >> 16, fixed.FileVersionLS & 0xffff)
    expected = (*map(int, APP_VERSION.split('.')), 0)
    if actual != expected:
        raise SystemExit(f'EXE 版本 {actual} 与当前应用版本 {APP_VERSION} 不一致，请重新构建 EXE。')
    if not audit_dpi_manifest(source)['ok']:
        raise SystemExit('待打包的 EXE 缺少有效的 Windows DPI 清单，请重新构建 EXE。')
    if args.isolated_test:
        output_dir = isolated_build_directory()
    output_dir.mkdir(parents=True, exist_ok=True)
    suffix = '-IsolatedTest' if args.isolated_test else ''
    target = output_dir / f'VideoCollector-Setup-v{APP_VERSION}{suffix}.exe'
    build_root = ROOT / 'build'
    build_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='installer-stage-', dir=build_root) as staging:
        stage = Path(staging)
        prepare_licenses(source, stage)
        command = [str(compiler), f'/DAppVersion={APP_VERSION}', f'/DSourceExe={source}', f'/DProjectDir={ROOT}',
                   f'/DPayloadDir={stage}', f'/DRuntimeDir={runtime_dir}', f'/DInstallerOutputDir={output_dir}', f'/DInstallerOutputName={target.stem}']
        if args.isolated_test:
            command.extend(['/DValidationBuild=1', '/DInstallerAppId={' + ISOLATED_TEST_APP_ID,
                            f'/DInstallerName={ISOLATED_TEST_APP_NAME}',
                            f'/DValidationInstallDir={output_dir / "installed"}'])
        command.append(str(ROOT / 'installer' / 'video_collector.iss'))
        subprocess.run(command, cwd=ROOT, check=True)
    if args.isolated_test:
        manifest = {'version': APP_VERSION, 'app_id': ISOLATED_TEST_APP_ID,
                    'installer': str(target.resolve()), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                    'shortcuts': False, 'launch_after_install': False, 'close_applications': False}
        (target.parent / 'isolated-installer-build.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(target)


if __name__ == '__main__':
    main()
