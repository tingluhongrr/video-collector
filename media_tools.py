"""Standalone exports. Never claim a complete video in the download archive."""
from dataclasses import replace
import math
import os
from pathlib import Path
import re
import tempfile
import threading

from collector import (download_paths, find_ffmpeg, local_download_date, preview_video,
                       settings_for_url, thumbnail_bytes)
from compatibility_encoder import EditingCompatibleMP4PP, _run_process
from cover_cache import export_cover
from download_plan import estimate, render_name
from download_targets import (filename_budget, filename_title, publish_media, truncate_filename,
                              utf16_length)
from download_task import run_download
from localization import tr
from path_manager import PathManager


class ExportCancelled(Exception):
    pass


def check_cancel(stop):
    if stop.is_set():
        raise ExportCancelled()


def parse_time(value):
    fields = value.strip().split(':')
    if not 1 <= len(fields) <= 3 or not all(re.fullmatch(r'[0-9]{1,6}', field) for field in fields):
        raise ValueError(tr('时间请填写秒数、分:秒或时:分:秒。'))
    seconds = 0
    for index, field in enumerate(fields):
        if index and int(field) >= 60:
            raise ValueError(tr('时间请填写秒数、分:秒或时:分:秒。'))
        seconds = seconds * 60 + int(field)
    return seconds


def interval(start, end, duration):
    start, end = parse_time(start), parse_time(end)
    if end <= start:
        raise ValueError(tr('结束时间必须晚于开始时间。'))
    if not isinstance(duration, (int, float)) or not math.isfinite(duration) or end > duration:
        raise ValueError(tr('时间超出视频时长，或站点未提供时长。'))
    return start, end


def timestamp(value):
    return f'{value // 3600:02d}-{value // 60 % 60:02d}-{value % 60:02d}'


def destination(folder, title, suffix, ext):
    folder = Path(folder).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=True)
    budget = filename_budget(folder)
    for index in range(1, 10001):
        ending = suffix + (f' ({index})' if index > 1 else '')
        limit = budget - utf16_length(ending)
        if limit < 1:
            raise ValueError(tr('保存目录路径过长，请选择更短的保存位置后重试。'))
        path = folder / (truncate_filename(filename_title(title), limit) + ending + ext)
        if not os.path.lexists(path):
            return path
    raise ValueError(tr('同名文件过多，请更换保存目录。'))


def output_title(item, settings):
    info = item['preview']
    fmt = estimate(info, item.get('quality', 'best'), settings.output_profile)
    return render_name(settings.filename_template, info, info.get('platform'), local_download_date(), fmt)


def save_artwork(item, settings, folder, stop):
    """Use the full-resolution preview cache. Refresh expired or absent artwork once."""
    check_cancel(stop)
    info = item['preview']
    url = info.get('url') or item['url']
    paths = download_paths(settings)
    target = destination(folder, output_title(item, settings), '', '.jpg')
    proxy = settings_for_url(settings, url).proxy
    for attempt in range(2):
        if attempt:
            check_cancel(stop)
            info = preview_video(url, settings, check_cancel=lambda: check_cancel(stop))
        status = export_cover(target, paths, info, info, thumbnail_bytes, proxy, stop)
        if status == 'saved':
            return target
        check_cancel(stop)
        if status == 'exists':
            raise FileExistsError(tr('同名文件已存在，已保留原文件。'))
    raise ValueError(tr('未取得有效封面，请重新解析或检查保存目录。'))


def verify_length(path, ffmpeg, seconds, stop):
    code, _, text = _run_process([ffmpeg, '-nostdin', '-hide_banner', '-i', path],
                                 lambda: check_cancel(stop), timeout=30)
    match = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
    if code != 1 or not match:
        raise ValueError(tr('无法核对片段时长，未保存。'))
    actual = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
    if abs(actual - seconds) > 0.35:
        raise ValueError(tr('实际时长与所选区间不符，未保存。'))


def download_clip(item, settings, folder, bounds, stop, progress):
    info = item['preview']
    start, end = interval(str(bounds[0]), str(bounds[1]), info.get('duration'))
    check_cancel(stop)
    target = destination(folder, output_title(item, settings),
                         f' [{timestamp(start)}_{timestamp(end)}]', '.mp4')
    # User data (archive, reports, queue, and finished videos) are never staging paths.
    with tempfile.TemporaryDirectory(prefix='vc-cut-') as scratch:
        paths = PathManager.for_parent(Path(scratch).resolve())
        paths.ensure()
        url = info.get('url') or item['url']
        # Resolve the active profile before changing roots. Keep cookie handling
        # in managed mode so an extractor never writes back to a user's file.
        request = replace(settings_for_url(settings, url), site_profiles={}, output=paths.video_dir,
                          data_directory=paths.data_dir, download=True,
                          quality=item.get('quality', 'best'), clip_range=(start, end),
                          create_video_folder=False, filename_template='clip-{id}', save_metadata=False,
                          save_cover=False, force_download=False, force_download_id='',
                          legacy_video_directories=(), history_data_directories=(), output_profile='editing')
        report = run_download(url, request, pause=threading.Event(),
                              stop=stop, emit=lambda _: None, progress_emit=progress)
        check_cancel(stop)
        row = report['items'][0]
        if row.get('status') != 'downloaded' or not row.get('confirmed_files'):
            raise ValueError(row.get('error') or row.get('hint') or tr('该视频暂不支持片段下载。'))
        source = Path(row['confirmed_files'][0]).resolve(strict=True)
        if source.parent != paths.video_dir or source.suffix.lower() != '.mp4':
            raise ValueError(tr('未能确认片段文件。'))
        verify_length(source, find_ffmpeg(settings.ffmpeg), end - start, stop)
        check_cancel(stop)
        publish_media(source, target, lambda: check_cancel(stop))
    return target


LOCAL_EXTENSIONS = ('.mp4', '.mkv', '.webm', '.mov', '.m4v', '.flv', '.avi', '.ts', '.m2ts', '.wmv')


def convert_video(source, settings, folder, stop, progress):
    """Encode into a private workspace. Existing inputs are never FFmpeg output paths."""
    from yt_dlp import YoutubeDL

    check_cancel(stop)
    source = Path(source).resolve(strict=True)
    if not source.is_file() or source.suffix.lower() not in LOCAL_EXTENSIONS:
        raise ValueError(tr('请选择支持的本地视频。'))
    ffmpeg = find_ffmpeg(settings.ffmpeg)
    if not ffmpeg:
        raise ValueError(tr('找不到 FFmpeg。'))
    target = destination(folder, source.stem, ' [H.264]', '.mp4')

    def check():
        check_cancel(stop)

    options = {'ffmpeg_location': str(ffmpeg), 'quiet': True, 'no_warnings': True, 'cachedir': False,
               'collector_check_pause': check,
               'collector_encoding_status': lambda stage, detail: progress({'stage': stage, 'detail': detail})}
    with tempfile.TemporaryDirectory(prefix='vc-convert-') as scratch:
        temporary = Path(scratch) / 'converted.mp4'
        with YoutubeDL(options, auto_init=False) as ydl:
            encoder = EditingCompatibleMP4PP(ydl, hardware_encoding=settings.hardware_encoding)
            encoder.run({'filepath': str(source), 'ext': source.suffix[1:]}, destination=temporary)
        check()
        publish_media(temporary, target, check)
    return target
