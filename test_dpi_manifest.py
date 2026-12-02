"""Windows manifest checks for the shipped desktop executable."""

import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.pe_dpi import audit_dpi_manifest, dpi_settings


MANIFEST = Path(__file__).resolve().parent / 'installer' / 'video_collector.manifest'


class ManifestTests(unittest.TestCase):
    def test_dpi_requires_both_windows_namespaces_and_preferred_fallback_order(self):
        data = MANIFEST.read_bytes()
        self.assertTrue(dpi_settings(data)['ok'])
        for invalid in (
            data.replace(b'true/pm', b'true'),
            data.replace(b'PerMonitorV2, PerMonitor', b'PerMonitor, PerMonitorV2'),
            data.replace(b'SMI/2016/WindowsSettings', b'SMI/2005/WindowsSettings'),
            data.replace(b'<dpiAware ', b'<otherSetting ').replace(b'</dpiAware>', b'</otherSetting>'),
            b'<invalid',
        ):
            with self.subTest(invalid_length=len(invalid)):
                self.assertFalse(dpi_settings(invalid)['ok'])

    @unittest.skipUnless(sys.platform == 'win32', 'Win32 resource update required')
    def test_actual_exe_resource_uses_manifest_not_sidecar_and_preserves_defaults(self):
        import PyInstaller
        from PyInstaller.utils.win32 import winmanifest

        bootloader_dir = Path(PyInstaller.__file__).parent / 'bootloader'
        bootloader = next(bootloader_dir.glob('Windows-*/runw.exe'))
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / 'manifest-test.exe'
            shutil.copyfile(bootloader, executable)
            executable.with_suffix('.exe.manifest').write_bytes(MANIFEST.read_bytes())
            self.assertFalse(audit_dpi_manifest(executable)['ok'])

            processed = winmanifest.create_application_manifest(MANIFEST.read_bytes())
            winmanifest.write_manifest_to_executable(str(executable), processed)
            audit = audit_dpi_manifest(executable)
            self.assertTrue(audit['ok'], audit)
            self.assertEqual(audit['manifests'][0]['dpiAwareness'], ['PerMonitorV2', 'PerMonitor'])

            actual = ET.fromstring(winmanifest.read_manifest_from_executable(str(executable)))
            default = ET.fromstring(winmanifest.create_application_manifest())
            preserved = (
                './/{urn:schemas-microsoft-com:asm.v3}requestedExecutionLevel',
                './/{urn:schemas-microsoft-com:compatibility.v1}supportedOS',
                './/{http://schemas.microsoft.com/SMI/2016/WindowsSettings}longPathAware',
                './/{urn:schemas-microsoft-com:asm.v1}assemblyIdentity',
            )
            for xpath in preserved:
                with self.subTest(element=xpath):
                    expected = [(node.attrib, (node.text or '').strip()) for node in default.findall(xpath)]
                    self.assertTrue(expected)
                    self.assertEqual([(node.attrib, (node.text or '').strip()) for node in actual.findall(xpath)],
                                     expected)


if __name__ == '__main__':
    unittest.main()
