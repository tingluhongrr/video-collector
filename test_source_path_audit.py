import unittest

from scripts.source_path_audit import audit_source, personal_path_lines


class SourcePathAuditTests(unittest.TestCase):
    def test_detects_windows_and_unix_personal_paths(self):
        lines = (
            r"Path('X:/my-downloads/video')",
            r"set TOOL=C:\Users\Example\bin\tool.exe",
            r"'Q:\\local\\tool'",
            "Path('/home/example/bin')",
            "Path('/Users/example/bin')",
            "Path('/mnt/d/example/bin')",
        )
        self.assertEqual(list(personal_path_lines('\n'.join(lines))), list(range(1, 7)))

    def test_allows_portable_paths_and_urls(self):
        lines = (r"%LocalAppData%\tool", r"C:\Windows", 'https://example.test/home/example',
                 'Path.home() / "Videos"', r"re.search(r'Video:\s*')")
        self.assertEqual(list(personal_path_lines('\n'.join(lines))), [])

    def test_release_source_contains_no_personal_paths(self):
        result = audit_source()
        self.assertTrue(result['ok'], result)
