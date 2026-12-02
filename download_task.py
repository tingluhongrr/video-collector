"""将当前视频放入独立进程，暂停时同时停止网络请求和 FFmpeg。"""
from __future__ import annotations

import ctypes
import json
import multiprocessing
import os
import signal
import tempfile
import threading
import time
from ctypes import wintypes
from datetime import datetime, timezone
from pathlib import Path


class _BasicLimits(ctypes.Structure):
    _fields_ = [('process_time', ctypes.c_longlong), ('job_time', ctypes.c_longlong),
                ('flags', wintypes.DWORD), ('min_working_set', ctypes.c_size_t),
                ('max_working_set', ctypes.c_size_t), ('active_processes', wintypes.DWORD),
                ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                ('scheduling', wintypes.DWORD)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [('basic', _BasicLimits), ('io_counters', ctypes.c_ulonglong * 6),
                ('process_memory', ctypes.c_size_t), ('job_memory', ctypes.c_size_t),
                ('peak_process_memory', ctypes.c_size_t), ('peak_job_memory', ctypes.c_size_t)]


class _ProcessTree:
    """Windows Job 保证暂停时不会留下继续传输或转码的子进程。"""

    def __init__(self):
        self.handle = None
        if os.name != 'nt':
            return
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        signatures = {
            'CreateJobObjectW': ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
            'SetInformationJobObject': ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
            'AssignProcessToJobObject': ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            'OpenProcess': ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            'TerminateJobObject': ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            'CloseHandle': ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result
        self.handle = self.api.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def attach(self, process):
        if self.handle is None:
            return
        # AssignProcessToJobObject 要求 PROCESS_SET_QUOTA | PROCESS_TERMINATE。
        handle = self.api.OpenProcess(0x0100 | 0x0001, False, process.pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self.api.AssignProcessToJobObject(self.handle, handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self.api.CloseHandle(handle)

    def stop(self, process):
        if self.handle is not None:
            if not self.api.TerminateJobObject(self.handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
        elif os.name != 'nt' and process.pid:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process.is_alive():
            process.terminate()

    def close(self):
        if self.handle is not None:
            self.api.CloseHandle(self.handle)
            self.handle = None


def _download_process(source, settings, journal, report_path, ready, pause):
    if os.name != 'nt':
        os.setsid()
    # 父进程先接管整个进程树，再允许任何网络请求或 FFmpeg 启动。
    ready.wait()
    from collector import collect
    lock = threading.Lock()
    with open(journal, 'a', encoding='utf-8', buffering=1) as stream:
        def send(kind, value):
            with lock:
                stream.write(json.dumps([kind, value], ensure_ascii=False) + '\n')
                stream.flush()

        try:
            result = collect(source, settings, emit=lambda text: send('log', text),
                             progress_emit=lambda event: send('progress', event),
                             pause=pause, report_path=report_path)
            send('result', result)
        except Exception as exc:
            from security_logging import redact_sensitive
            send('error', redact_sensitive(str(exc)))


def _interrupted_report(source, settings, report_path, status):
    from collector import atomic_json, download_paths
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        report = {'created_at': datetime.now(timezone.utc).isoformat(),
                  'mode': 'download' if settings.download else 'metadata',
                  'video_root': str(download_paths(settings).video_dir),
                  'items': [], 'report_path': str(report_path)}
    if not report['items']:
        report['items'].append({'input': source, 'status': status})
    hint = ('已暂停；保留已下载部分，点击“继续下载”重试。' if status == 'paused' else
            '已停止；已下载文件和未完成部分均已保留，可重新选择任务重试。')
    for row in report['items']:
        if row['status'] in ('processing', 'cancelled', 'paused'):
            row.update(status=status, hint=hint)
            row.pop('error', None)
    report['counts'] = {status: sum(row['status'] == status for row in report['items'])
                        for status in sorted({row['status'] for row in report['items']})}
    atomic_json(report_path, report)
    return report


def _paused_report(source, settings, report_path):
    return _interrupted_report(source, settings, report_path, 'paused')


def run_download(source, settings, *, pause, stop=None, emit, progress_emit):
    """在后台线程运行；暂停或停止先协作关闭，再结束卡住的整个进程树。"""
    from collector import FROZEN, ROOT, download_paths, task_report_path
    paths = download_paths(settings)
    paths.ensure(install_dir=ROOT if FROZEN else None)
    report_path = task_report_path(paths)
    if pause.is_set():
        return _paused_report(source, settings, report_path)
    if stop is not None and stop.is_set():
        return _interrupted_report(source, settings, report_path, 'cancelled')
    context = multiprocessing.get_context('spawn')
    ready, child_pause = context.Event(), context.Event()
    tree = _ProcessTree()
    process, temporary = None, None
    try:
        if paths.data_dir != paths.video_dir:
            journals = paths.cache / 'journals'
            if journals.resolve() != journals:
                raise ValueError('任务暂存目录包含指向其他位置的链接。')
            journals.mkdir(parents=True, exist_ok=True)
        else:
            journals = None
        temporary = tempfile.TemporaryDirectory(prefix='video-collector-task-', dir=journals)
        journal = Path(temporary.name) / 'events.jsonl'
        journal.touch()
        process = context.Process(target=_download_process,
                                  args=(source, settings, journal, report_path, ready, child_pause),
                                  daemon=True)
        process.start()
        tree.attach(process)
        ready.set()
        result, error, pause_started = None, None, None
        # 使用独立日志文件而不是共享队列：进程被中断也不会锁住后续下载。
        with journal.open('r', encoding='utf-8', errors='replace') as stream:
            def drain():
                nonlocal result, error
                for count in range(100):
                    offset = stream.tell()
                    line = stream.readline()
                    if not line.endswith('\n'):
                        stream.seek(offset)
                        return count
                    kind, value = json.loads(line)
                    if kind == 'log':
                        emit(value)
                    elif kind == 'progress':
                        progress_emit(value)
                    elif kind == 'result':
                        result = value
                    elif kind == 'error':
                        error = value
                return 100

            while True:
                drain()
                if result is not None or not process.is_alive():
                    while drain() == 100:
                        pass
                    break
                if pause.is_set() or (stop is not None and stop.is_set()):
                    if pause_started is None:
                        child_pause.set()
                        pause_started = time.monotonic()
                    if time.monotonic() - pause_started >= 0.15:
                        tree.stop(process)
                        process.join(timeout=1)
                        while drain() == 100:
                            pass
                        break
                process.join(timeout=0.04)
        if process.is_alive():
            tree.stop(process)
        process.join(timeout=1)
        if process.is_alive():
            raise RuntimeError('下载进程尚未退出，请关闭程序后重试。')
        if result is not None:
            if (stop is not None and stop.is_set() and not pause.is_set()
                    and any(row.get('status') in ('paused', 'processing') for row in result.get('items', []))):
                return _interrupted_report(source, settings, report_path, 'cancelled')
            return result
        if pause.is_set() or (stop is not None and stop.is_set()):
            status = 'paused' if pause.is_set() else 'cancelled'
            result = _interrupted_report(source, settings, report_path, status)
            emit(('已暂停' if status == 'paused' else '已停止') + '，已下载的文件和未完成部分均已保留。')
            emit('任务报告：' + str(report_path))
            return result
        raise RuntimeError(error or f'下载进程异常退出（{process.exitcode}），请查看运行日志。')
    finally:
        try:
            if process is not None and process.pid is not None:
                if process.is_alive():
                    tree.stop(process)
                process.join(timeout=1)
                if not process.is_alive():
                    process.close()
        finally:
            tree.close()
            if temporary is not None:
                temporary.cleanup()
