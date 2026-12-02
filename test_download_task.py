"""Real spawned-process cancellation with local HTTP and a child process tree."""
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import collector
import download_task
from test_segmented_integration import TestServer


def fixture_download_process(source, settings, journal, report_path, ready, pause):
    """Replace platform extraction while exercising actual spawn/HTTP/job cleanup."""
    import urllib.request
    if os.name != 'nt':
        os.setsid()
    ready.wait()
    settings.output.mkdir(parents=True, exist_ok=True)
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    (settings.output / 'pids.json').write_text(json.dumps([os.getpid(), child.pid]), encoding='utf-8')
    report = {'items': [{'input': source, 'status': 'processing'}],
              'report_path': str(report_path), 'counts': {'processing': 1}}
    collector.atomic_json(report_path, report)
    with open(journal, 'a', encoding='utf-8', buffering=1) as events:
        def send(kind, value):
            events.write(json.dumps([kind, value]) + '\n')
            events.flush()

        with urllib.request.urlopen(source, timeout=5) as response, \
                (settings.output / 'transfer.part').open('wb') as output:
            count = 0
            while chunk := response.read(65536):
                output.write(chunk)
                output.flush()
                count += len(chunk)
                send('progress', {'stage': 'downloading', 'downloaded': count})
                if 'blocked=1' in source:
                    # Simulate a stuck socket/FFmpeg process that cannot notice
                    # cooperative cancellation. The parent must kill its Job.
                    time.sleep(60)
                if pause.is_set():
                    report['items'][0]['status'] = 'paused'
                    report['counts'] = {'paused': 1}
                    collector.atomic_json(report_path, report)
                    send('result', report)
                    return
        report['items'][0]['status'] = 'downloaded'
        report['counts'] = {'downloaded': 1}
        collector.atomic_json(report_path, report)
        send('log', 'committed')
        send('result', report)


def pid_alive(pid):
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    api.OpenProcess.restype = ctypes.c_void_p
    api.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    api.GetExitCodeProcess.restype = ctypes.c_int
    api.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = api.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(api.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        api.CloseHandle(handle)


class DownloadTaskTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / 'downloads'
        self.settings = collector.Settings(output=self.output, download=True, interval=0)
        self.pause, self.stop = threading.Event(), threading.Event()

    def assert_tree_stopped(self):
        pids = json.loads((self.output / 'pids.json').read_text(encoding='utf-8'))
        deadline = time.monotonic() + 3
        while any(pid_alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertTrue(all(not pid_alive(pid) for pid in pids), pids)

    def run_transfer(self, *, blocked=False, pause=False, stop_after_commit=False):
        server = TestServer(supports_range=False, delay=.01)
        self.addCleanup(server.close)
        if stop_after_commit:
            server.payload = b'complete payload'
        source = server.url + ('?blocked=1' if blocked else '')
        logs = []

        def progress(event):
            if not stop_after_commit and event.get('downloaded', 0) >= 65536:
                if pause:
                    self.pause.set()
                self.stop.set()

        def emit(message):
            logs.append(message)
            if stop_after_commit and message == 'committed':
                self.stop.set()

        started = time.monotonic()
        with patch.object(download_task, '_download_process', fixture_download_process):
            report = download_task.run_download(source, self.settings, pause=self.pause, stop=self.stop,
                                                emit=emit, progress_emit=progress)
        self.assertLess(time.monotonic() - started, 10)
        self.assert_tree_stopped()
        return report, logs

    def test_pause_preserves_partial_file_and_releases_entire_process_tree(self):
        report, _ = self.run_transfer(pause=True)
        self.assertEqual(report['counts'], {'paused': 1}, report)
        self.assertGreater((self.output / 'transfer.part').stat().st_size, 0)
        self.assertFalse((self.output / 'archive.txt').exists())

    def test_stop_kills_stuck_process_and_preserves_partial_without_success(self):
        report, logs = self.run_transfer(blocked=True)
        self.assertEqual(report['counts'], {'cancelled': 1}, report)
        self.assertIn('已停止', report['items'][0]['hint'])
        self.assertTrue(any('已停止' in message for message in logs))
        self.assertGreater((self.output / 'transfer.part').stat().st_size, 0)
        self.assertFalse((self.output / 'archive.txt').exists())

    def test_cooperative_stop_normalizes_child_paused_result_to_cancelled(self):
        report, _ = self.run_transfer()
        self.assertEqual(report['counts'], {'cancelled': 1}, report)

    def test_already_committed_success_is_preserved_when_stop_arrives(self):
        report, _ = self.run_transfer(stop_after_commit=True)
        self.assertEqual(report['counts'], {'downloaded': 1}, report)
        self.assertEqual((self.output / 'transfer.part').read_bytes(), b'complete payload')

    def test_stop_before_start_does_not_spawn_a_process(self):
        self.stop.set()
        with patch.object(download_task.multiprocessing, 'get_context') as context:
            report = download_task.run_download('source', self.settings, pause=self.pause, stop=self.stop,
                                                emit=lambda _: None, progress_emit=lambda _: None)
        context.assert_not_called()
        self.assertEqual(report['counts'], {'cancelled': 1})
        self.assertEqual(json.loads(Path(report['report_path']).read_text(encoding='utf-8'))['counts'],
                         {'cancelled': 1})

    def test_pause_takes_precedence_over_stop(self):
        self.pause.set()
        self.stop.set()
        with patch.object(download_task.multiprocessing, 'get_context') as context:
            report = download_task.run_download('source', self.settings, pause=self.pause, stop=self.stop,
                                                emit=lambda _: None, progress_emit=lambda _: None)
        context.assert_not_called()
        self.assertEqual(report['counts'], {'paused': 1})


if __name__ == '__main__':
    unittest.main()
