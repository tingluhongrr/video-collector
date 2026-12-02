"""Release tooling guards must reject personal data and the production installer."""
import io
import json
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app_version import APP_VERSION
from build_installer import ISOLATED_TEST_APP_ID
from scripts import release_verify as release
from scripts.platform_verify import scrub


class ReleaseToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_target_cannot_be_boundary_parent_or_sibling(self):
        for path in (self.root, self.root / '..', self.root.parent / (self.root.name + '-other')):
            with self.subTest(path=path), self.assertRaises(ValueError):
                release.inside(path, self.root)
        self.assertEqual(release.inside(self.root / 'child' / 'file.json', self.root),
                         (self.root / 'child' / 'file.json').resolve())

    def test_junction_or_symlink_escape_is_rejected_when_resolved(self):
        boundary = self.root / 'boundary'
        outside = self.root / 'outside'
        boundary.mkdir()
        outside.mkdir()
        # Exercise the canonical-path comparison without depending on Windows
        # Developer Mode being enabled for filesystem symlink creation.
        original = Path.resolve
        def resolved(path, *args, **kwargs):
            return original(outside if path == boundary / 'link' else path, *args, **kwargs)
        with patch.object(Path, 'resolve', resolved), self.assertRaises(ValueError):
            release.inside(boundary / 'link', boundary)

    def test_archive_rejects_private_files_in_nested_or_windows_paths(self):
        for name in ('settings.json', 'x/settings.json', r'x\cookies\youtube.cookies.txt',
                     'reports/history.json', 'some.mp4', 'download.part', '.env', 'test_gui.py',
                     r'Q:\some\resource.dll', '../escaped.dll'):
            with self.subTest(name=name):
                self.assertTrue(release.forbidden_member(name))
        for name in ('site_config.pyc', 'yt_dlp/cookies.pyc', 'assets/video-collector.ico',
                     'imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe', 'runtime/node.EXE'):
            with self.subTest(name=name):
                self.assertFalse(release.forbidden_member(name))

    def test_compiled_scan_finds_nested_path_constants_and_absolute_code_filenames(self):
        synthetic_path = r'Q:\example\personal-folder'
        source = 'def broken():\n    return ("keep", ' + repr(synthetic_path) + ')\n'
        code = compile(source, 'collector.py', 'exec')
        violations = list(release.code_path_violations('collector', code))
        self.assertEqual(violations, [
            {'module': 'collector', 'function': 'broken', 'line': 1, 'kind': 'personal_path_constant'},
        ])
        self.assertNotIn(synthetic_path, str(violations))

        portable = 'url = "https://example.test/home/fixture"\npath = "%LocalAppData%/tool"'
        self.assertFalse(list(release.code_path_violations('collector', compile(portable, 'collector.py', 'exec'))))
        for filename in (r'Q:\build\collector.py', '/tmp/build/collector.py'):
            violations = list(release.code_path_violations('collector', compile(portable, filename, 'exec')))
            self.assertEqual([item['kind'] for item in violations], ['absolute_code_filename'])

    def test_bundle_audit_requires_paired_license_metadata_and_exact_runtime_asset_locations(self):
        resources = {
            'assets/video-collector.ico', 'assets/video-collector-window.png', 'base_library.zip',
            '_tkinter.pyd', '_tcl_data/init.tcl', '_tk_data/tk.tcl', 'certifi/cacert.pem',
            'Cryptodome/Cipher/_raw_aes.pyd', 'runtime/node.EXE',
            'yt_dlp_ejs/yt/solver/core.min.js', 'yt_dlp_ejs/yt/solver/lib.min.js',
            'imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe', 'python313.dll', 'tcl86t.dll', 'tk86t.dll',
            'yt_dlp-1.0.dist-info/licenses/LICENSE', 'yt_dlp-1.0.dist-info/METADATA',
            'yt_dlp_ejs-1.0.dist-info/licenses/LICENSE', 'yt_dlp_ejs-1.0.dist-info/METADATA',
        }
        self.assertEqual(release.missing_bundle_files(resources), [])
        resources -= {'certifi/cacert.pem', 'yt_dlp_ejs-1.0.dist-info/METADATA'}
        resources |= {'someone-else/cacert.pem', 'yt_dlp_ejs-2.0.dist-info/METADATA'}
        self.assertEqual(release.missing_bundle_files(resources),
                         ['certifi/cacert.pem', 'yt_dlp_ejs: license and version metadata'])

    def test_source_guard_blocks_executable_inspection_on_failure(self):
        output = self.root / 'report'
        audit = {'checked_files': 1, 'violations': [{'file': 'collector.py', 'line': 2}], 'ok': False}
        with patch.object(release, 'isolated_build_directory', return_value=self.root), \
                patch.object(release, 'audit_source', return_value=audit), \
                patch.object(release, 'audit_archive') as archive, \
                patch.object(sys, 'argv', ['release_verify.py', '--archive-only', '--output', str(output)]), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(release.main(), 1)
        archive.assert_not_called()
        result = json.loads((output / 'release-verification.json').read_text(encoding='utf-8'))
        self.assertEqual(result['source_audit'], audit)
        self.assertFalse(result['ok'])

    def manifest(self):
        installer = self.root / f'VideoCollector-Setup-v{APP_VERSION}-IsolatedTest.exe'
        installer.write_bytes(b'synthetic installer bytes')
        record = {'version': APP_VERSION, 'app_id': ISOLATED_TEST_APP_ID,
                  'installer': str(installer.resolve()), 'sha256': release.sha256(installer),
                  'shortcuts': False, 'launch_after_install': False, 'close_applications': False}
        (self.root / 'isolated-installer-build.json').write_text(json.dumps(record), encoding='utf-8')
        return installer, record

    def test_verified_isolated_manifest_accepts_exact_payload(self):
        installer, _ = self.manifest()
        with patch.object(release, 'isolated_build_directory', return_value=self.root):
            self.assertEqual(release.verify_installer_manifest(installer), installer.resolve())

    def test_manifest_cannot_authorize_production_app_id(self):
        installer, record = self.manifest()
        record['app_id'] = release.PRODUCTION_APP_ID
        (self.root / 'isolated-installer-build.json').write_text(json.dumps(record), encoding='utf-8')
        with patch.object(release, 'isolated_build_directory', return_value=self.root), self.assertRaises(ValueError):
            release.verify_installer_manifest(installer)

    def test_changed_installer_payload_is_rejected(self):
        installer, _ = self.manifest()
        installer.write_bytes(b'changed after manifest')
        with patch.object(release, 'isolated_build_directory', return_value=self.root), self.assertRaises(ValueError):
            release.verify_installer_manifest(installer)

    def test_manifest_cannot_enable_shortcuts_or_auto_launch(self):
        installer, record = self.manifest()
        for field in ('shortcuts', 'launch_after_install', 'close_applications'):
            changed = {**record, field: True}
            (self.root / 'isolated-installer-build.json').write_text(json.dumps(changed), encoding='utf-8')
            with self.subTest(field=field), patch.object(release, 'isolated_build_directory', return_value=self.root), self.assertRaises(ValueError):
                release.verify_installer_manifest(installer)

    def test_platform_logs_scrub_signed_urls_and_session_values(self):
        value = scrub('https://user:password@cdn.test/a?signature=secret Cookie: private Authorization=token')
        for secret in ('password@', 'cdn.test', 'signature=secret', 'private', '=token'):
            self.assertNotIn(secret, value)
        self.assertIn('[REDACTED]', value)

    def test_upgrade_baseline_rejects_wrong_windows_version_before_compiling(self):
        executable = self.root / 'old.exe'
        executable.write_bytes(b'synthetic PE stand-in')
        with patch.object(release, 'pe_versions', return_value=((1, 1, 0, 0), (1, 1, 0, 0))), \
                patch.object(release, 'find_compiler') as compiler, self.assertRaises(ValueError):
            release.compile_previous_installer(executable, self.root / 'stage')
        compiler.assert_not_called()


class ReleaseBuildGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parent
        cls.hook = runpy.run_path(str(cls.root / 'build_hooks' / 'hook-Cryptodome.py'))

    def test_runtime_collection_excludes_crypto_tests_and_source_copies(self):
        modules = self.hook['hiddenimports']
        self.assertIn('Cryptodome.Cipher.AES', modules)
        self.assertIn('Cryptodome.Protocol.KDF', modules)
        self.assertFalse(any('SelfTest' in module for module in modules))
        for source, _ in self.hook['datas']:
            self.assertNotIn('SelfTest', Path(source).parts)
            self.assertNotEqual(Path(source).suffix.casefold(), '.py')

    def test_runtime_collection_keeps_raw_native_crypto_and_original_licenses(self):
        binaries = self.hook['binaries']
        aes = [(source, dest) for source, dest in binaries if Path(source).name.startswith('_raw_aes.')]
        self.assertTrue(aes, 'Cookie decryption requires the raw AES native library')
        self.assertTrue(all(Path(dest).as_posix() == 'Cryptodome/Cipher' for _, dest in aes))
        license_files = []
        for source, _ in self.hook['datas']:
            path = Path(source)
            if path.is_dir():
                license_files.extend(path.rglob('LICENSE*'))
            elif 'license' in path.name.casefold():
                license_files.append(path)
        self.assertTrue(license_files, 'Keep upstream license/metadata while removing development tests')
        self.assertTrue(all(path.is_file() for path in license_files))

    def test_certifi_data_collection_keeps_roots_without_test_sources(self):
        from PyInstaller.utils.hooks import collect_data_files
        data = collect_data_files('certifi')
        self.assertTrue(any(Path(source).name == 'cacert.pem' for source, _ in data))
        self.assertFalse(any('tests' in Path(source).parts or Path(source).suffix == '.py' for source, _ in data))


if __name__ == '__main__':
    unittest.main()
