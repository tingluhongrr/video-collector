"""Run the regression suite, build a fresh Windows EXE and audit that artifact."""
import argparse
from datetime import datetime
import gc
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_version import APP_VERSION, EXE_NAME
from build_installer import isolated_build_directory
from scripts.source_path_audit import audit_source


class MainThreadResult(unittest.TextTestResult):
    def startTest(self, test):
        gc.collect()
        super().startTest(test)


def run_tests(directory):
    temporary = directory / 'temp'
    temporary.mkdir()
    environment = {'TEMP': str(temporary), 'TMP': str(temporary), 'NO_PROXY': '127.0.0.1,localhost,::1'}
    previous = {key: os.environ.get(key) for key in environment}
    os.environ.update(environment)
    try:
        with (directory / 'tests.log').open('w', encoding='utf-8', buffering=1) as log:
            suite = unittest.defaultTestLoader.discover(str(ROOT))
            result = unittest.TextTestRunner(stream=log, verbosity=2, resultclass=MainThreadResult).run(suite)
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return {'run': result.testsRun, 'failures': len(result.failures), 'errors': len(result.errors),
            'skipped': len(result.skipped), 'ok': result.wasSuccessful() and not result.skipped and result.testsRun > 0}


def run_stage(directory, stage, script, *arguments):
    command = [sys.executable, '-X', 'utf8', str(ROOT / script), *map(str, arguments)]
    print(f'Running {stage} ...', flush=True)
    with (directory / f'{stage}.log').open('w', encoding='utf-8') as log:
        completed = subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    return {'exit_code': completed.returncode, 'ok': completed.returncode == 0}


def verify_and_package(output, audit_dir, installer, report):
    """Use the same built executable for diagnostics, installer and portable files."""
    if not all(report[stage]['ok'] for stage in ('source', 'tests', 'exe_build')):
        raise RuntimeError('A successful build and regression report are required.')
    executable = output / EXE_NAME / f'{EXE_NAME}.exe'
    report['frozen_audit'] = run_stage(output, 'frozen-audit', 'scripts/release_verify.py',
                                       '--exe', executable, '--output', audit_dir)
    audit_report = audit_dir / 'release-verification.json'
    if audit_report.is_file():
        (output / 'release-verification.json').write_bytes(audit_report.read_bytes())
    if not report['frozen_audit']['ok']:
        raise RuntimeError('Frozen EXE verification failed; see frozen-audit.log and release-verification.json.')
    if installer:
        report['installer_build'] = run_stage(output, 'installer-build', 'build_installer.py',
                                              '--source-exe', executable, '--output-dir', output)
        if not report['installer_build']['ok']:
            raise RuntimeError('Installer build failed; see installer-build.log.')
    portable = shutil.make_archive(str(output / (EXE_NAME + '-Portable')), 'zip',
                                   root_dir=output, base_dir=EXE_NAME)
    report['portable'] = Path(portable).name
    report['ok'] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, help='New output directory; existing releases are not overwritten')
    parser.add_argument('--installer', action='store_true', help='Build the production installer after verification')
    args = parser.parse_args()
    if sys.platform != 'win32' or sys.prefix == sys.base_prefix:
        raise SystemExit('Run this workflow on Windows with the project .venv.')
    os.chdir(ROOT)
    label = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    output = (args.output_dir or ROOT / 'releases' / f'v{APP_VERSION}-{label}').resolve()
    output.mkdir(parents=True, exist_ok=False)
    audit_dir = isolated_build_directory() / f'workflow-{label}'
    report = {'version': APP_VERSION, 'ok': False}
    try:
        print('Running source audit and regression tests ...', flush=True)
        report['source'] = audit_source(ROOT)
        report['tests'] = run_tests(output)
        if not report['source']['ok'] or not report['tests']['ok']:
            raise RuntimeError('Source audit or regression tests did not pass.')
        report['exe_build'] = run_stage(output, 'exe-build', 'build_exe.py', '--dist-dir', output)
        if not report['exe_build']['ok']:
            raise RuntimeError('EXE build failed; see exe-build.log.')
        verify_and_package(output, audit_dir, args.installer, report)
    except Exception as exc:
        report['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        (output / 'release-workflow.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'ok': report['ok'], 'output': str(output)}, ensure_ascii=False), flush=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
