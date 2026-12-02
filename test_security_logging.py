import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from security_logging import redact_sensitive


class SecurityLoggingTests(unittest.TestCase):
    def test_cookie_and_auth_headers_never_expose_values(self):
        text = 'Cookie: session=COOKIE_SECRET; x=OTHER_SECRET\nAuthorization: Bearer AUTH_SECRET\nfailed: 403'
        result = redact_sensitive(text)
        for secret in ('COOKIE_SECRET', 'OTHER_SECRET', 'AUTH_SECRET'):
            self.assertNotIn(secret, result)
        self.assertIn('failed: 403', result)

    def test_proxy_userinfo_and_signed_queries_are_hidden(self):
        text = 'Proxy http://USER_SECRET:PASS_SECRET@localhost:7890; https://cdn.test/v?token=TOKEN_SECRET&signature=SIG_SECRET&quality=720'
        result = redact_sensitive(text)
        for secret in ('USER_SECRET', 'PASS_SECRET', 'TOKEN_SECRET', 'SIG_SECRET'):
            self.assertNotIn(secret, result)
        self.assertIn('localhost:7890', result)
        self.assertIn('quality=720', result)

    def test_dict_and_assignment_credentials_are_hidden(self):
        text = "headers={'Cookie': 'session=COOKIE_SECRET', 'Authorization': 'Bearer AUTH_SECRET'} cookie=RAW_SECRET password='PASSWORD SECRET'"
        result = redact_sensitive(text)
        for secret in ('COOKIE_SECRET', 'AUTH_SECRET', 'RAW_SECRET', 'PASSWORD SECRET'):
            self.assertNotIn(secret, result)

    def test_unquoted_cookie_assignments_hide_all_cookie_fields(self):
        for label in ('cookie', 'Set-Cookie'):
            text = label + '=session=COOKIE_SECRET; other=SECOND_SECRET\nHTTP 403'
            result = redact_sensitive(text)
            self.assertNotIn('COOKIE_SECRET', result)
            self.assertNotIn('SECOND_SECRET', result)
            self.assertIn('HTTP 403', result)

    def test_douyin_session_and_signature_query_parameters_are_hidden(self):
        result = redact_sensitive('https://example.test/video?msToken=TOKEN_SECRET&X-Bogus=SIGN_SECRET&a_bogus=ALT_SECRET')
        for value in ('TOKEN_SECRET', 'SIGN_SECRET', 'ALT_SECRET'):
            self.assertNotIn(value, result)

    def test_authorization_assignment_hides_scheme_and_value(self):
        result = redact_sensitive('Proxy-Authorization=Bearer AUTH_SECRET\nHTTP 407')
        self.assertNotIn('AUTH_SECRET', result)
        self.assertIn('HTTP 407', result)

    def test_useful_errors_are_preserved_and_redaction_is_idempotent(self):
        text = 'Cookie 文件不存在；磁盘空间不足，HTTP 403，FFmpeg 校验失败'
        self.assertEqual(redact_sensitive(text), text)
        result = redact_sensitive('http://user:pass@localhost:80 cookie=secret')
        self.assertEqual(redact_sensitive(result), result)

    def test_ytdlp_logger_redacts_all_public_log_methods(self):
        from collector import Logger
        messages = []
        logger = Logger(messages.append)
        for method in (logger.debug, logger.warning, logger.error):
            method('HTTP failed: http://user:PROXY_SECRET@localhost:7890 Cookie: COOKIE_SECRET')
        self.assertEqual(len(messages), 3)
        for message in messages:
            self.assertNotIn('PROXY_SECRET', message)
            self.assertNotIn('COOKIE_SECRET', message)
            self.assertIn('HTTP failed', message)

    def test_failed_collection_report_and_log_redact_network_credentials(self):
        from collector import Settings, collect
        from yt_dlp import YoutubeDL
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            messages = []
            with patch.object(YoutubeDL, 'extract_info', side_effect=RuntimeError(
                    'proxy http://user:PROXY_SECRET@localhost:7890 Authorization: Bearer AUTH_SECRET')):
                result = collect('https://www.youtube.com/watch?v=BaW_jenozKc',
                                 Settings(output=output, interval=0), emit=messages.append)
            self.assertEqual(result['counts'], {'failed': 1})
            persisted = '\n'.join(path.read_text(encoding='utf-8') for path in output.rglob('*.json'))
            for secret in ('PROXY_SECRET', 'AUTH_SECRET'):
                self.assertNotIn(secret, '\n'.join(messages))
                self.assertNotIn(secret, persisted)


if __name__ == '__main__':
    unittest.main()
