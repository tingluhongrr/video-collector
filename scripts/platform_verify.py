"""Bounded, unauthenticated real-platform checks; no personal settings are read.

Samples come from the installed yt-dlp extractor tests. Each platform case runs
in a separate process. Downloads require --download and remain local/private.
This diagnostic overrides only networking/budget options on the real engine.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from build_installer import isolated_build_directory
from scripts.release_verify import inside, run_process, sha256, write_json

CASES = {
    'youtube': 'https://www.youtube.com/watch?v=jNQXAC9IVRw',
    'bilibili': 'https://www.bilibili.com/video/BV1nx411u79K?p=1',
    'bilibili_part': 'https://www.bilibili.com/video/BV1bK411W797?p=2',
    'douyin': 'https://www.douyin.com/video/6961737553342991651',
}
MAX_BYTES = 30 * 1024 * 1024


def scrub(message):
    message = str(message)
    # Signed CDN URLs, session headers, and proxy credentials are not useful evidence.
    message = re.sub(r'https?://[^\s<>\"\']+', '[URL]', message)
    message = re.sub(r'(?i)(cookie|authorization|token|password|signature|sessionid)\s*[:=]\s*[^\s,;]+',
                     r'\1=[REDACTED]', message)
    return message[-1800:]


def worker(case, output, allow_download):
    import collector
    import media_downloader
    import requests
    from PIL import Image
    from yt_dlp.utils import DownloadError
    from io import BytesIO

    original = media_downloader.VideoDownloader

    class BudgetDownloader(original):
        def __init__(self, params=None, *args, **kwargs):
            options = dict(params or {})
            options.update(proxy='', cachedir=False, socket_timeout=10, retries=0,
                           fragment_retries=0, extractor_retries=0, max_filesize=MAX_BYTES)
            # No personal browser/session configuration is imported.
            options.pop('cookiefile', None)
            options.pop('cookiesfrombrowser', None)
            super().__init__(options, *args, **kwargs)

    media_downloader.VideoDownloader = BudgetDownloader
    url = CASES[case]
    result = {'case': case, 'url': url, 'uses_personal_cookies': False, 'proxy': 'disabled',
              'download_requested': allow_download, 'max_file_bytes': MAX_BYTES,
              'parse': {'status': 'not_run'}, 'cover': {'status': 'not_run'},
              'download': {'status': 'not_run'}}
    logs = []
    started = time.monotonic()
    emit = lambda message: logs.append(scrub(message))
    # The public vertical sample has 1024/1280 heights and no 360-height format.
    quality = '1024' if case == 'douyin' else '360'
    result['explicit_test_quality_height'] = quality
    settings = collector.Settings(output=output / 'downloads', download=True, quality=quality,
                                  interval=0, cookies=None, proxy='', site_profiles={},
                                  output_profile='editing', hardware_encoding='cpu')
    try:
        info = collector.preview_video(url, settings, emit)
        result['parse'] = {'status': 'passed', **{key: info.get(key) for key in (
            'id', 'title', 'uploader', 'duration', 'platform', 'qualities')}}
        thumbnail = info.get('thumbnail')
        if thumbnail:
            try:
                with requests.Session() as session:
                    session.trust_env = False
                    with session.get(thumbnail, timeout=(5, 10), stream=True,
                                     headers={'User-Agent': 'Mozilla/5.0'}) as response:
                        response.raise_for_status()
                        data = bytearray()
                        for chunk in response.iter_content(65536):
                            data.extend(chunk)
                            if len(data) > 5 * 1024 * 1024:
                                raise ValueError('封面超过 5 MiB 上限。')
                        with Image.open(BytesIO(data)) as cover:
                            dimensions = cover.size
                            cover.verify()
                        (output / 'cover.bin').write_bytes(data)
                        result['cover'] = {'status': 'passed', 'bytes': len(data), 'dimensions': dimensions}
            except Exception as exc:
                result['cover'] = {'status': 'failed', 'error': scrub(exc)}
        else:
            result['cover'] = {'status': 'failed', 'error': '平台没有返回封面地址。'}
        duration = info.get('duration')
        if not allow_download:
            result['download'] = {'status': 'not_requested'}
        elif not isinstance(duration, (int, float)) or not 0 < duration <= 120:
            result['download'] = {'status': 'budget_skipped', 'reason': '只下载时长已知且不超过 120 秒的公开短片。'}
        else:
            def progress(event):
                if (event.get('downloaded') or 0) > MAX_BYTES or (event.get('total') or 0) > MAX_BYTES:
                    raise DownloadError('平台验证下载超过 30 MiB 预算。')

            report = collector.collect(url, settings, emit, progress_emit=progress,
                                       report_path=output / 'collector-report.json')
            rows = report.get('items', [])
            row = rows[0] if len(rows) == 1 else {}
            if row.get('status') == 'downloaded':
                files = [Path(value) for value in row.get('files', [])]
                result['download'] = {'status': 'passed', 'files': [
                    {'name': path.name, 'bytes': path.stat().st_size, 'sha256': sha256(path)} for path in files],
                    'metadata_saved': Path(row.get('metadata', '')).is_file(),
                    'output_video_codec': row.get('output_video_codec'),
                    'output_audio_codec': row.get('output_audio_codec')}
            else:
                result['download'] = {'status': 'failed', 'error': scrub(row.get('error') or row.get('hint') or '未生成成功记录。')}
    except Exception as exc:
        stage = 'download' if result['parse']['status'] == 'passed' else 'parse'
        result[stage] = {'status': 'failed', 'error': scrub(exc), 'hint': scrub(collector.error_hint(str(exc)))}
    result['seconds'] = round(time.monotonic() - started, 3)
    result['logs'] = logs[-30:]
    write_json(output / 'platform-result.json', result)
    return 0 if result['parse']['status'] == 'passed' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=isolated_build_directory() / 'platform-checks')
    parser.add_argument('--download', action='store_true', help='Actually download eligible public short videos')
    parser.add_argument('--case', choices=list(CASES), action='append', help='Defaults to every case')
    parser.add_argument('--timeout', type=int, default=90, help='Wall-clock timeout per case, 20–180 seconds')
    parser.add_argument('--worker', choices=list(CASES), help=argparse.SUPPRESS)
    args = parser.parse_args()
    output = inside(args.output, isolated_build_directory())
    if args.worker:
        output.mkdir(parents=True, exist_ok=True)
        return worker(args.worker, output, args.download)
    if not 20 <= args.timeout <= 180:
        parser.error('--timeout must be between 20 and 180 seconds')
    output.mkdir(parents=True, exist_ok=False)
    env = os.environ.copy()
    for key in list(env):
        if key.casefold() in {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'}:
            env.pop(key)
    env['PYTHONIOENCODING'] = 'utf-8'
    results = []
    for case in args.case or list(CASES):
        directory = inside(output / case, output)
        directory.mkdir()
        command = [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--worker', case,
                   '--output', str(directory)]
        if args.download:
            command.append('--download')
        execution = run_process(command, directory, env, args.timeout)
        report_path = directory / 'platform-result.json'
        data = json.loads(report_path.read_text(encoding='utf-8')) if report_path.is_file() else {
            'case': case, 'url': CASES[case], 'parse': {'status': 'timeout' if execution['timed_out'] else 'failed'},
            'cover': {'status': 'unverified'}, 'download': {'status': 'unverified'}}
        results.append({**data, 'process': execution})
        print(json.dumps({'case': case, 'parse': data['parse']['status'],
                          'download': data['download']['status']}, ensure_ascii=False), flush=True)
    report = {'scope': 'public yt-dlp test URLs; no personal cookies/settings; no proxy; bounded network options',
              'results': results, 'all_parsing_passed': all(row['parse']['status'] == 'passed' for row in results),
              'authorized_cookie_scenarios': 'not verified: no account cookies supplied'}
    write_json(output / 'platform-verification.json', report)
    print(json.dumps({'report': str(output / 'platform-verification.json')}, ensure_ascii=False))
    return 0 if report['all_parsing_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
