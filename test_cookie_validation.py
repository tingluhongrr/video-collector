"""Real malformed cookie files must never appear in messages or stderr."""
import contextlib
import io
import tempfile
import tkinter as tk
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

from cookie_validation import CookieValidationError, safe_cookie_jar
from settings_ui import SiteSettings
from site_config import import_cookies
from test_gui import destroy_root, make_test_app


SECRET = 'SYNTHETIC_COOKIE_VALUE_NEVER_REAL'
HEADER = '# Netscape HTTP Cookie File\n'


class CookieFileValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='vc-cookie-validation-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)

    def write(self, text, name='input.txt'):
        source = self.directory / name
        source.write_text(text, encoding='utf-8')
        return source

    def test_malformed_files_never_expose_rows_in_errors_warnings_or_stderr(self):
        valid = f'.youtube.com\tTRUE\t/\tFALSE\t2147483647\tSID\t{SECRET}\n'
        cases = {
            'domain_flag': valid.replace('\tTRUE\t', '\tFALSE\t', 1),
            'too_many_columns': valid.rstrip('\n') + '\textra\n',
            'too_few_columns': valid.replace('\tSID\t', '\t'),
            'invalid_expiry': valid.replace('2147483647', SECRET),
            'overflow_expiry': valid.replace('2147483647', '9' * 400),
            'invalid_secure': valid.replace('\tFALSE\t', '\tsecret-flag\t'),
            'json': '{"SID":"' + SECRET + '"}\n',
            'missing_header': valid,
        }
        for name, row in cases.items():
            with self.subTest(case=name):
                text = row if name in ('json', 'missing_header') else HEADER + row
                source = self.write(text)
                stdout, stderr = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                        warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    with self.assertRaises(CookieValidationError) as result:
                        safe_cookie_jar(source)
                output = str(result.exception) + stdout.getvalue() + stderr.getvalue()
                output += '\n'.join(str(item.message) for item in caught)
                self.assertNotIn(SECRET, output)
                self.assertEqual(stderr.getvalue(), '')
                self.assertFalse(caught)
                self.assertIn('Netscape', str(result.exception))

    def test_valid_httponly_zero_expiry_and_domain_expiry_filtering_are_preserved(self):
        source = self.write(HEADER +
            f'.youtube.com\tTRUE\t/\tFALSE\t0\tSESSION\t{SECRET}\n' +
            '#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t2147483647\tHTTP\tvalid\n' +
            '.youtube.com\tTRUE\t/\tFALSE\t1\tEXPIRED\told\n' +
            '.douyin.com\tTRUE\t/\tFALSE\t2147483647\tOTHER\tother\n')
        jar = safe_cookie_jar(source)
        self.assertEqual(len(jar), 4)
        session = next(cookie for cookie in jar if cookie.name == 'SESSION')
        self.assertIsNone(session.expires)
        self.assertTrue(session.discard)
        httponly = next(cookie for cookie in jar if cookie.name == 'HTTP')
        self.assertTrue(httponly.has_nonstandard_attr('HTTPOnly'))
        result = import_cookies(source, self.directory / 'managed', 'youtube')
        self.assertEqual(result['count'], 2)
        stored = safe_cookie_jar(result['path'])
        self.assertEqual({cookie.name for cookie in stored}, {'SESSION', 'HTTP'})
        self.assertTrue(next(cookie for cookie in stored if cookie.name == 'HTTP').has_nonstandard_attr('HTTPOnly'))

    def test_utf8_bom_and_no_final_newline_are_accepted(self):
        source = self.write('\ufeff' + HEADER + f'www.youtube.com\tFALSE\t/\tFALSE\t\tSID\t{SECRET}')
        jar = safe_cookie_jar(source)
        self.assertEqual(len(jar), 1)
        self.assertEqual(next(iter(jar)).value, SECRET)

    def test_failed_import_preserves_existing_cookie_and_status_files(self):
        source = self.write(HEADER + f'.youtube.com\tTRUE\t/\tFALSE\t0\tSID\t{SECRET}\n')
        target = self.directory / 'managed'
        result = import_cookies(source, target, 'youtube')
        before = {path.name: path.read_bytes() for path in target.iterdir()}
        source.write_text(HEADER + f'.youtube.com\tFALSE\t/\tFALSE\t0\tSID\t{SECRET}\n', encoding='utf-8')
        with self.assertRaises(CookieValidationError):
            import_cookies(source, target, 'youtube')
        self.assertEqual({path.name: path.read_bytes() for path in target.iterdir()}, before)
        self.assertTrue(Path(result['path']).exists())

    def test_unreadable_file_error_contains_no_input_path(self):
        with self.assertRaises(CookieValidationError) as result:
            safe_cookie_jar(self.directory / SECRET)
        self.assertNotIn(SECRET, str(result.exception))
        self.assertIn('读取', str(result.exception))

    def test_loader_uses_validated_snapshot_when_original_file_changes(self):
        source = self.write(HEADER + f'.youtube.com\tTRUE\t/\tFALSE\t0\tSID\t{SECRET}\n')
        from yt_dlp.cookies import YoutubeDLCookieJar
        original = YoutubeDLCookieJar.load

        def change_file_then_load(jar, stream, *args, **kwargs):
            source.write_text('invalid file now', encoding='utf-8')
            self.assertIsInstance(stream, io.StringIO)
            return original(jar, stream, *args, **kwargs)

        with patch.object(YoutubeDLCookieJar, 'load', new=change_file_then_load):
            jar = safe_cookie_jar(source)
        self.assertEqual(next(iter(jar)).value, SECRET)


class CookieErrorDisplayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='vc-cookie-ui-')
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.root = tk.Tk()
        self.root.withdraw()
        self.app = make_test_app(self.root)
        self.dialog = SiteSettings(self.app, self.directory)
        self.dialog.dialog.withdraw()
        self.addCleanup(self.close_gui)

    def close_gui(self):
        if not self.dialog._closed:
            self.dialog.close()
        destroy_root(self.root)

    def poll_dialog(self):
        if self.dialog._poll_job is not None:
            self.dialog.dialog.after_cancel(self.dialog._poll_job)
            self.dialog._poll_job = None
        self.dialog.poll()

    def test_real_malformed_cookie_cannot_appear_in_settings_note(self):
        source = self.directory / 'bad.txt'
        source.write_text(HEADER + f'.youtube.com\tFALSE\t/\tFALSE\t0\tSID\t{SECRET}\n', encoding='utf-8')
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.dialog.start('youtube', lambda: import_cookies(source, self.directory / 'managed', 'youtube'))
            self.dialog._worker.join(5)
            self.assertFalse(self.dialog._worker.is_alive())
            self.poll_dialog()
        self.assertFalse(self.dialog.busy)
        self.assertIn('Netscape', self.dialog.note.get())
        self.assertNotIn(SECRET, self.dialog.note.get() + stderr.getvalue())

    def test_unexpected_cookie_operation_error_uses_safe_actionable_message(self):
        def fail():
            raise RuntimeError(SECRET)

        self.dialog.start('youtube', fail)
        self.dialog._worker.join(5)
        self.poll_dialog()
        self.assertNotIn(SECRET, self.dialog.note.get())
        self.assertIn('Cookie', self.dialog.note.get())
        self.assertEqual(str(self.dialog.save_button['state']), 'normal')


if __name__ == '__main__':
    unittest.main()
