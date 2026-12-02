"""Streaming cover download cancellation and budget checks without networking."""
import threading
import unittest
from unittest.mock import patch

import requests

from collector import thumbnail_bytes


URL = 'https://covers.example.invalid/video.jpg'


class RawStream:
    def __init__(self, chunks, on_read=None):
        self.chunks = iter(chunks)
        self.on_read = on_read
        self.calls = []
        self.closed = False
        self.released = False

    def read1(self, amount, *, decode_content):
        self.calls.append((amount, decode_content))
        if self.on_read is not None:
            self.on_read(len(self.calls))
        return next(self.chunks)

    def close(self):
        self.closed = True

    def release_conn(self):
        self.released = True


def response_for(chunks, on_read=None):
    # Use requests' real context manager/close implementation so cancellation
    # must actually release both its raw stream and the connection.
    response = requests.Response()
    response.status_code = 200
    response.url = URL
    response.raw = RawStream(chunks, on_read)
    return response


class ThumbnailFetchTests(unittest.TestCase):
    def assert_closed(self, response):
        self.assertTrue(response.raw.closed)
        self.assertTrue(response.raw.released)

    def test_pre_cancelled_request_does_not_contact_network(self):
        cancel = threading.Event()
        cancel.set()
        with patch('requests.get') as get:
            self.assertIsNone(thumbnail_bytes(URL, cancel=cancel))
        get.assert_not_called()

    def test_mid_stream_cancellation_closes_response_without_reading_next_block(self):
        cancel = threading.Event()
        response = response_for([b'first block', b'should not read', b''], on_read=lambda _: cancel.set())
        with patch('requests.get', return_value=response):
            self.assertIsNone(thumbnail_bytes(URL, cancel=cancel))
        self.assertEqual(response.raw.calls, [(65536, True)])
        self.assert_closed(response)

    def test_cancellation_after_headers_skips_all_body_reads_and_closes_response(self):
        cancel = threading.Event()
        response = response_for([b'should not read'])

        def get(*args, **kwargs):
            cancel.set()
            return response

        with patch('requests.get', side_effect=get):
            self.assertIsNone(thumbnail_bytes(URL, cancel=cancel))
        self.assertEqual(response.raw.calls, [])
        self.assert_closed(response)

    def test_trickling_stream_stops_at_total_fifteen_second_budget(self):
        response = response_for([b'a', b'b', b'never read'])
        with patch('requests.get', return_value=response), \
                patch('collector.time.monotonic', side_effect=[100.0, 100.0, 107.0, 107.0, 115.0]):
            with self.assertRaisesRegex(TimeoutError, '封面获取超时'):
                thumbnail_bytes(URL)
        self.assertEqual(response.raw.calls, [(65536, True), (65536, True)])
        self.assert_closed(response)

    def test_eof_after_budget_is_not_accepted_as_success(self):
        response = response_for([b''])
        with patch('requests.get', return_value=response), \
                patch('collector.time.monotonic', side_effect=[100.0, 100.0, 116.0]):
            with self.assertRaisesRegex(TimeoutError, '封面获取超时'):
                thumbnail_bytes(URL)
        self.assertEqual(len(response.raw.calls), 1)
        self.assert_closed(response)

    def test_over_five_mib_is_rejected_and_connection_is_closed(self):
        response = response_for([b'x' * 65536] * 80 + [b'x', b'never read'])
        with patch('requests.get', return_value=response):
            with self.assertRaisesRegex(ValueError, '5 MB'):
                thumbnail_bytes(URL)
        self.assertEqual(len(response.raw.calls), 81)
        self.assertTrue(all(call == (65536, True) for call in response.raw.calls))
        self.assert_closed(response)

    def test_normal_bytes_proxy_and_timeouts_are_passed_to_requests(self):
        proxy = 'http://127.0.0.1:7890'
        response = response_for([b'abc', b'\x00def', b''])
        with patch('requests.get', return_value=response) as get:
            self.assertEqual(thumbnail_bytes(URL, proxy), b'abc\x00def')
        get.assert_called_once_with(URL, timeout=(5, 3), stream=True,
                                    proxies={'http': proxy, 'https': proxy},
                                    headers={'User-Agent': 'Mozilla/5.0'})
        self.assertEqual(response.raw.calls, [(65536, True)] * 3)
        self.assert_closed(response)

    def test_missing_or_unsupported_cover_url_does_not_contact_network(self):
        with patch('requests.get') as get:
            for url in (None, '', 'file:///private.png', 'data:image/png;base64,AAAA'):
                with self.subTest(url=url):
                    self.assertIsNone(thumbnail_bytes(url))
        get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
