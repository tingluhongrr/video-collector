"""指定链接的视频采集器；默认只采集信息，--download 才下载。"""
from __future__ import annotations

import argparse
import hashlib
import math
import re
import shutil
import sys
import time
import uuid
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from download_plan import (DEFAULT_TEMPLATE, FLOORS, POLICIES, estimate, plans_for, prefer_minimum,
                           quality_label, render_name, resolution, validate_template)
from download_targets import (filename_title, folder_target, lock_output_directory, metadata_at,
                              publish_media, select_video_target, utf16_length)
from path_manager import PathManager, default_paths, load_paths
from persistence import atomic_json
from security_logging import redact_sensitive

RESOURCE_ROOT = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, 'frozen', False))
ROOT = Path(sys.executable).resolve().parent if FROZEN else RESOURCE_ROOT


DEFAULT_OUTPUT = default_paths().video_dir

from updater import bootstrap
try:
    UPDATE_NOTICE = bootstrap(load_paths().updates)
except (OSError, ValueError):
    UPDATE_NOTICE = '无法读取所选目录的组件更新，正在使用随程序提供的版本。'


def dependency_help() -> str:
    return '请使用重新打包的最新版 EXE。' if FROZEN else '请运行 install.bat 安装或更新依赖。'

HOSTS = {
    'bilibili.com': 'bilibili', 'www.bilibili.com': 'bilibili',
    'm.bilibili.com': 'bilibili', 'b23.tv': 'bilibili',
    'youtube.com': 'youtube', 'www.youtube.com': 'youtube',
    'm.youtube.com': 'youtube', 'youtu.be': 'youtube',
    'douyin.com': 'douyin', 'www.douyin.com': 'douyin',
    'v.douyin.com': 'douyin', 'www.iesdouyin.com': 'douyin',
    'iesdouyin.com': 'douyin',
}
SHORT_HOSTS = {'b23.tv', 'v.douyin.com'}


def validate_host(url: str) -> str:
    p = urlsplit(url)
    if (p.scheme not in ('http', 'https') or p.hostname not in HOSTS
            or p.username or p.password or p.port not in (None, 80, 443)):
        raise ValueError('仅支持哔哩哔哩、YouTube、抖音的视频链接。')
    return HOSTS[p.hostname]


def normalize_url(url: str) -> str:
    validate_host(url)
    p = urlsplit(url)
    host, path, q = p.hostname, p.path, parse_qs(p.query)
    if host in SHORT_HOSTS:
        if not re.fullmatch(r'/[A-Za-z0-9_-]+/?', path):
            raise ValueError('无效的分享短链接。')
        return f'https://{host}{path}'
    if HOSTS[host] == 'bilibili':
        match = re.fullmatch(r'/video/(BV[A-Za-z0-9]{10}|av\d+)/?', path)
        if match:
            part = q.get('p', ['1'])[0]
            if not part.isdigit() or int(part) < 1:
                raise ValueError('B 站分 P 必须为正整数。')
            return f'https://www.bilibili.com/video/{match[1]}?p={int(part)}'
    elif HOSTS[host] == 'youtube':
        vid = q.get('v', [''])[0] if path == '/watch' else ''
        match = re.fullmatch(r'/(?:shorts/|embed/)?([A-Za-z0-9_-]{11})/?', path)
        if match and (host == 'youtu.be' or path.startswith(('/shorts/', '/embed/'))):
            vid = match[1]
        if re.fullmatch(r'[A-Za-z0-9_-]{11}', vid):
            return 'https://www.youtube.com/watch?' + urlencode({'v': vid})
    else:
        match = re.fullmatch(r'/(?:video|share/video)/(\d+)/?', path)
        vid = match[1] if match else q.get('modal_id', [''])[0]
        if vid.isdigit():
            return f'https://www.douyin.com/video/{vid}'
    raise ValueError('请提供具体视频链接，不支持主页、搜索页或播放列表。')


def parse_inputs(text: str) -> tuple[list[str], list[dict]]:
    """接受每行链接或手机分享文案；保留错误行，避免静默遗漏。"""
    urls, errors, seen = [], [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        candidates = re.findall(r'https?://[^\s<>"\u3000\u4e00-\u9fff]+', line)
        if not candidates and re.fullmatch(r'BV[A-Za-z0-9]{10}', line):
            candidates = ['https://www.bilibili.com/video/' + line]
        if not candidates:
            errors.append({'input': line, 'status': 'failed', 'error': '未找到视频链接。'})
        for candidate in candidates:
            candidate = candidate.rstrip('.,;!?)]}，。；！）】')
            try:
                url = normalize_url(candidate)
                if url not in seen:
                    urls.append(url)
                    seen.add(url)
            except ValueError as exc:
                errors.append({'input': candidate, 'status': 'failed', 'error': str(exc)})
    return urls, errors


def resolve_short(url: str, proxy: str | None = None) -> str:
    if urlsplit(url).hostname not in SHORT_HOSTS:
        return normalize_url(url)
    import requests
    # 每一跳先检查平台域名，避免将任意地址交给通用提取器。
    with requests.Session() as session:
        if proxy:
            session.proxies.update({'http': proxy, 'https': proxy})
        for _ in range(6):
            validate_host(url)
            with session.get(url, allow_redirects=False, timeout=20, stream=True,
                             headers={'User-Agent': 'Mozilla/5.0'}) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers['Location'])
                    continue
                response.raise_for_status()
                if urlsplit(url).hostname in SHORT_HOSTS:
                    raise ValueError('短链接未返回视频地址，请在浏览器打开后复制完整视频链接。')
                return normalize_url(url)
    raise ValueError('短链接跳转次数过多，请使用完整视频链接。')


@dataclass
class Settings:
    output: Path = DEFAULT_OUTPUT
    download: bool = False
    quality: str = '1080'
    cookies: str | None = None
    proxy: str | None = None
    interval: float = 2.0
    ffmpeg: str | None = None
    node: str | None = None
    site_profiles: dict = field(default_factory=dict)
    force_download: bool = False
    force_download_id: str = ''
    segment_workers: int = 4
    # Preserve programmatic callers' existing format policy; the desktop and CLI
    # explicitly choose the new editing profile by default.
    output_profile: str = 'original'
    hardware_encoding: str = 'auto'
    cookie_auto_refresh: bool = False
    cookie_refresh_destination: str | None = None
    cookie_browser: str = ''
    browser_profile: str = ''
    create_video_folder: bool = False
    save_metadata: bool = True
    data_directory: Path | None = None
    legacy_video_directories: tuple[Path, ...] = ()
    history_data_directories: tuple[Path, ...] = ()
    filename_template: str = DEFAULT_TEMPLATE
    minimum_quality: int = 0
    quality_policy: str = 'skip'
    save_cover: bool = False
    # Only used by the isolated clip worker. Never persisted as a full-video job.
    clip_range: tuple[int, int] | None = None


class QualityHold(Exception):
    """The selected video should not be committed without a decision."""


def download_paths(settings):
    if settings.data_directory is None:
        return PathManager.legacy(settings.output)
    return PathManager(settings.output, settings.data_directory)


def _youtube_cookie_paths(settings, cookies):
    paths = download_paths(settings)
    paths.validate(install_dir=ROOT if FROZEN else None)
    if not cookies:
        return str(paths.cookies / 'youtube.cookies.txt'), None
    source = Path(cookies).resolve()
    if settings.data_directory is None or source.is_relative_to(paths.cookies):
        return cookies, None
    digest = hashlib.sha256(str(source).casefold().encode('utf-8')).hexdigest()[:20]
    destination = paths.cookies / f'youtube-{digest}.cookies.txt'
    if destination.resolve() != destination:
        raise ValueError('Cookie 文件指向数据目录外，请重新导入 Cookie。')
    return (str(destination) if destination.is_file() else cookies), str(destination)


def settings_for_url(settings: Settings, url: str) -> Settings:
    platform = validate_host(url)
    if platform not in settings.site_profiles:
        if platform != 'youtube':
            return replace(settings, cookie_auto_refresh=False)
        if not settings.cookie_auto_refresh:
            return settings
        cookies, destination = _youtube_cookie_paths(settings, settings.cookies)
        return replace(settings, cookies=cookies, cookie_refresh_destination=destination)
    profile = settings.site_profiles[platform]
    from site_config import youtube_refresh_config
    refresh = youtube_refresh_config(profile) if platform == 'youtube' else {
        'cookie_auto_refresh': False, 'cookie_browser': '', 'browser_profile': ''}
    cookies = profile.get('cookies') or None
    refresh_destination = None
    if refresh['cookie_auto_refresh']:
        cookies, refresh_destination = _youtube_cookie_paths(settings, cookies)
    return replace(settings, cookies=cookies, cookie_refresh_destination=refresh_destination,
                   proxy=profile.get('proxy') or None, **refresh)


def find_ffmpeg(explicit: str | None = None) -> str | None:
    if explicit:
        p = Path(explicit)
        if p.is_dir():
            p = p / ('ffmpeg.exe' if sys.platform == 'win32' else 'ffmpeg')
        if not p.is_file():
            raise ValueError('FFmpeg 路径不存在。')
        return str(p.resolve())
    if executable := shutil.which('ffmpeg'):
        return executable
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        return None


def find_node(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    packaged = RESOURCE_ROOT / 'runtime' / 'node.exe'
    if packaged.is_file():
        return str(packaged)
    return shutil.which('node')


class Logger:
    def __init__(self, emit):
        self.emit = emit

    def debug(self, message):
        if not message.startswith('[debug] '):
            self.emit(redact_sensitive(message))

    def warning(self, message):
        self.emit('提示：' + redact_sensitive(message))

    def error(self, message):
        self.emit('错误：' + redact_sensitive(message))


def local_download_date():
    """按每条任务开始时的电脑本地日期归类，跨午夜的队列可落入不同日期。"""
    return datetime.now().strftime('%Y-%m-%d')


def video_output_paths(output, platform, info, day, force_download_id=''):
    """Return the date-based layout used by per-video folders."""
    target = folder_target(output, platform, info, day, force_download_id)
    return target.directory, video_filename_template(target.directory, target.stem, info)


def video_filename_template(directory, stem, info):
    # 用字段值传递每个路径组件，避免标题和保存目录中的 %PATH% / $PATH 被展开。
    target = directory / stem
    info['_collector_path_parts'] = list(target.parts[1:])
    template = target.anchor + '/'.join(
        f'%(_collector_path_parts.{i})s' for i in range(len(info['_collector_path_parts']))) + '.%(ext)s'
    return template


def error_hint(message: str) -> str:
    from youtube_auth import youtube_auth_reason
    if 'YouTube 自动刷新' in message:
        return redact_sensitive(message)
    reason = youtube_auth_reason(message)
    if reason == 'verification':
        return 'YouTube 要求验证当前登录。请在浏览器确认视频可播放；已开启自动刷新时程序会尝试读取指定浏览器一次。'
    if reason in ('expired', 'login'):
        if 'youtube' in message.lower():
            return 'YouTube 登录信息已失效或需要登录。请确认浏览器已登录，并在站点设置开启自动刷新或更新 Cookie。'
        return '当前站点需要有效的登录信息。请确认浏览器已登录，并到该站点的 Cookie 设置更新登录信息。'
    lower = message.lower()
    if any(text in lower for text in ('no space left', 'disk full', '[errno 28]', 'winerror 112', '空间不足')):
        return '磁盘空间不足。请释放保存位置所在磁盘的空间，或更换保存位置后重试；已下载部分已保留。'
    if any(text in lower for text in ('winerror 32', 'winerror 33', 'sharing violation', '文件被占用', 'being used by another process')):
        return '下载文件正被其他程序占用。请关闭相关播放器、编辑器或文件预览后重试；已有文件已保留。'
    if any(text in lower for text in ('permission denied', 'permissionerror', 'access is denied', 'winerror 5', '[errno 13]', '权限不足')):
        return '没有写入或读取文件的权限。请检查保存目录权限，或选择当前用户可写入的目录后重试。'
    if '校验失败' in message:
        return '文件校验未通过，原文件或未完成分段已保留；请查看日志并检查后重新下载。'
    if any(text in message for text in ('原下载文件已保留', '剪辑兼容转换', '转换结果未通过')):
        return '剪辑兼容处理未完成，原下载文件已保留；请查看日志，也可切换“保留原编码”后重新下载。'
    if 'unexpected_eof_while_reading' in lower or 'eof occurred in violation' in lower:
        return ('视频文件的 HTTPS 连接被提前中断。请稍后重试，或检查网络和代理；'
                'B站下载会尝试接口提供的备用节点。')
    if any(text in lower for text in ('proxyerror', 'proxy connection', 'cannot connect to proxy', 'tunnel connection failed')):
        return '代理连接失败。请检查站点设置中的代理地址，并确认代理服务正在运行后重试。'
    if any(text in lower for text in ('timed out', 'timeout', '超时')):
        return '网络请求超时。请检查网络和代理后重试；已下载部分会尽量继续使用，其他队列任务仍可继续处理。'
    if 'ffmpeg' in lower and any(text in lower for text in ('not found', 'unable to', 'cannot', 'failed', '不存在', '无法启动')):
        return 'FFmpeg 无法正常运行。请检查组件和文件权限，必要时重新安装程序；原下载文件已保留。'
    if 'requested format' in lower:
        return '该视频没有符合所选画质上限的可用格式，请在画质选择中改为“最高可用画质”（best）后重试。'
    if 'douyin' in lower or '抖音' in message:
        if '图文作品' in message or '不一致' in message:
            return message
        return ('抖音解析未成功。请先在浏览器确认同一视频可播放，完成站点验证后，'
                '到“站点设置 / Cookie 管理”更新抖音 Cookie；若仍失败，请查看运行日志中的具体错误并检查代理。')
    if 'cookie' in lower or 'sign in' in lower or 'login' in lower:
        return '请到“站点设置 / Cookie 管理”尝试更新 Cookie：从浏览器读取或导入新的 cookies.txt，并确认视频可以播放。'
    if '412' in lower or '429' in lower:
        return '平台限制了请求频率或要求验证。请降低频率、稍后再试，并在浏览器确认访问情况。'
    if '403' in lower:
        return '平台拒绝访问（403）。请检查网络和代理、更新采集组件，并确认浏览器能播放该视频；此错误不能单独证明 Cookie 已过期。'
    if 'unavailable' in lower or 'not available' in lower:
        return '请在浏览器确认视频未删除、当前账号和地区可以访问。'
    if 'timed out' in lower or 'connection' in lower:
        return '请检查网络；YouTube 需要本机能够访问，必要时填写已有代理地址。'
    return '请检查链接和日志；平台接口变化时，' + dependency_help()


def validate_settings(settings):
    if settings.clip_range is not None:
        start, end = settings.clip_range
        if not settings.download or type(start) is not int or type(end) is not int or not 0 <= start < end:
            raise ValueError('请检查片段的开始和结束时间。')
    validate_template(settings.filename_template)
    if type(settings.minimum_quality) is not int or settings.minimum_quality not in FLOORS:
        raise ValueError('请从可用的最低画质选项中选择。')
    if settings.quality_policy not in POLICIES:
        raise ValueError('请选择有效的低画质处理方式。')
    if settings.output_profile not in ('original', 'editing'):
        raise ValueError('输出编码模式必须为 original 或 editing。')
    if settings.hardware_encoding not in ('auto', 'cpu'):
        raise ValueError('转码加速方式必须为 auto 或 cpu。')
    if type(settings.segment_workers) is not int or not 1 <= settings.segment_workers <= 16:
        raise ValueError('下载分段数必须为 1 到 16 的整数。')
    if settings.quality != 'best' and not (settings.quality.isdigit() and 0 < int(settings.quality) <= 32768):
        raise ValueError('清晰度必须是 best 或有效的视频高度。')
    if not 0 <= settings.interval <= 3600:
        raise ValueError('任务间隔必须在 0 到 3600 秒之间。')
    if settings.cookies:
        cookie_path = Path(settings.cookies)
        if not cookie_path.is_file() and not settings.cookie_auto_refresh:
            raise ValueError('Cookie 文件不存在。')
        # Validate privately before yt-dlp opens the externally configured file:
        # its raw parser diagnostics can otherwise include cookie contents.
        from cookie_validation import safe_cookie_jar
        if cookie_path.is_file():
            safe_cookie_jar(cookie_path)
    if settings.node and not Path(settings.node).is_file():
        raise ValueError('Node.js 路径不存在。')
    if settings.force_download_id and not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', settings.force_download_id):
        raise ValueError('重新下载标识无效。')
    if any(type(option) is not bool for option in (settings.create_video_folder, settings.save_metadata, settings.save_cover)):
        raise ValueError('下载文件管理设置必须为布尔值。')


def extraction_options(settings, emit):
    runtimes = {'deno': {}}
    if node := find_node(settings.node):
        runtimes['node'] = {'path': node}
    options = {'noplaylist': True, 'playlistend': 1, 'ignoreerrors': False,
               'quiet': True, 'noprogress': True, 'socket_timeout': 20,
               'logger': Logger(emit), 'js_runtimes': runtimes, 'cachedir': False}
    if settings.cookies:
        options['cookiefile'] = settings.cookies
    if settings.proxy:
        options['proxy'] = settings.proxy
    return options


def check_video(info):
    if not isinstance(info, dict) or not info or info.get('_type', 'video') != 'video':
        raise ValueError('地址未解析为单个视频，请使用完整视频页面链接。')
    video_id = info.get('id')
    if (not isinstance(video_id, (str, int)) or isinstance(video_id, bool)
            or not str(video_id).strip()):
        raise ValueError('平台未返回有效的视频标识，请稍后重试或更新采集组件。')
    if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming'):
        raise ValueError('当前仅支持已发布的视频，不采集正在直播或未开始的直播。')


def _positive_dimension(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return int(number) if math.isfinite(number) and number.is_integer() and 0 < number <= 32768 else None


def _preview_text(value):
    return str(value) if isinstance(value, (str, int, float, bool)) else None


def preview_video(source: str, settings: Settings, emit=lambda _: None, *, check_cancel=lambda: None) -> dict:
    """只读取视频信息；不会创建下载目录或启动下载。"""
    from media_downloader import VideoDownloader
    settings = settings_for_url(settings, source)
    validate_settings(settings)
    url = resolve_short(source, settings.proxy)
    from youtube_auth import extracted_video
    with extracted_video(VideoDownloader, extraction_options(settings, emit), url, settings, emit,
                         check=check_cancel) as (ydl, info):
        check_video(info)
        resolutions = {}
        formats = info.get('formats')
        for fmt in formats if isinstance(formats, (list, tuple)) else []:
            if not isinstance(fmt, dict):
                continue
            height = _positive_dimension(fmt.get('height'))
            if fmt.get('vcodec') == 'none' or not height or fmt.get('has_drm'):
                continue
            width = _positive_dimension(fmt.get('width'))
            resolutions[height] = {'height': height, 'width': width,
                                   'label': f"{width or '?'} × {height}"}
        result = {key: _preview_text(info.get(key)) for key in ('id', 'title', 'uploader', 'description')}
        result['title'] = result['title'] or '未命名视频'
        result['uploader'] = result['uploader'] or _preview_text(info.get('channel'))
        duration = info.get('duration')
        try:
            result['duration'] = (duration if isinstance(duration, (int, float)) and not isinstance(duration, bool)
                                  and math.isfinite(duration) and duration >= 0 else None)
        except OverflowError:
            result['duration'] = None
        result['thumbnail'] = info.get('thumbnail') if isinstance(info.get('thumbnail'), str) else None
        result.update(url=url, platform=validate_host(url), plans=plans_for(info),
                      qualities=[resolutions[key] for key in sorted(resolutions, reverse=True)])
        return result


def thumbnail_bytes(url, proxy=None, *, cancel=None):
    """限制封面下载体积与超时；失败不影响视频下载。"""
    if not url or urlsplit(url).scheme not in ('http', 'https'):
        return None
    if cancel is not None and cancel.is_set():
        return None
    import requests
    proxies = {'http': proxy, 'https': proxy} if proxy else None
    deadline = time.monotonic() + 15
    with requests.get(url, timeout=(5, 3), stream=True, proxies=proxies,
                      headers={'User-Agent': 'Mozilla/5.0'}) as response:
        response.raise_for_status()
        data = bytearray()
        # read1 returns after a received block, rather than waiting to fill a
        # large chunk. This lets cancellation and the total budget be checked
        # even when a connection trickles bytes without a read timeout.
        while True:
            if cancel is not None and cancel.is_set():
                return None
            if time.monotonic() >= deadline:
                raise TimeoutError('封面获取超时，可单独重试。')
            chunk = response.raw.read1(65536, decode_content=True)
            if cancel is not None and cancel.is_set():
                return None
            if time.monotonic() >= deadline:
                raise TimeoutError('封面获取超时，可单独重试。')
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > 5 * 1024 * 1024:
                raise ValueError('封面超过 5 MB，已跳过。')
        return bytes(data)


class DownloadPaused(Exception):
    """用户暂停当前下载，不作为下载失败或节点故障重试。"""


def task_report_path(paths):
    return paths.reports / (datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:8] + '.json')


def _historical_archive_entries(paths, legacy_video_roots, past_data_roots):
    archives = {PathManager.legacy(root).archive for root in (*legacy_video_roots, *past_data_roots)}
    entries = set()
    for archive in archives - {paths.archive}:
        try:
            entries.update(line.strip() for line in archive.read_text(encoding='utf-8-sig').splitlines()
                           if line.strip())
        except (OSError, UnicodeError):
            # Previous locations may be on disconnected drives.
            continue
    return entries


def collect(text: str, settings: Settings, emit=print, stop=None, progress_emit=None,
            pause=None, report_path=None) -> dict:
    validate_settings(settings)
    if not settings.download and not settings.save_metadata:
        raise ValueError('仅保存信息需要先开启“保存视频元数据”。')
    urls, rows = parse_inputs(text)
    if not urls and not rows:
        raise ValueError('请先粘贴至少一个视频链接。')
    paths = download_paths(settings)
    paths.ensure(install_dir=ROOT if FROZEN else None)
    with lock_output_directory(paths):
        return _collect(urls, rows, settings, paths, emit, stop, progress_emit, pause, report_path)


def _collect(urls, rows, settings, paths, emit, stop, progress_emit, pause, report_path):
    from media_downloader import VideoDownloader, EnsureMP4PP
    from media_validation import validate_media, MediaValidationError
    from segmented_downloader import validation_marker
    from download_history import find_download

    output = paths.video_dir
    managed = paths.video_dir != paths.data_dir
    report_path = Path(report_path) if report_path is not None else task_report_path(paths)
    if managed and (report_path.parent.resolve() != paths.reports or report_path.is_symlink()):
        raise ValueError('任务报告须保存在数据目录的 reports 文件夹中。')
    report = {'created_at': datetime.now(timezone.utc).isoformat(),
              'mode': 'download' if settings.download else 'metadata', 'items': rows,
              'report_path': str(report_path), 'video_root': str(output)}
    ffmpeg = find_ffmpeg(settings.ffmpeg) if settings.download else None
    if settings.download and not ffmpeg:
        raise ValueError('输出 MP4 需要 FFmpeg。' + dependency_help())
    cap = '' if settings.quality == 'best' else f'[height<={settings.quality}]'
    runtimes = {'deno': {}}
    node = find_node(settings.node)
    if node:
        runtimes['node'] = {'path': node}
    resolved_seen = set()
    force_download_id = (settings.force_download_id or uuid.uuid4().hex[:12]) if settings.force_download else ''
    layout = 'folder' if settings.create_video_folder else 'flat'
    legacy_roots = (output, *settings.legacy_video_directories)
    historical_archive = (_historical_archive_entries(paths, legacy_roots, settings.history_data_directories)
                          if managed and settings.download else set())
    atomic_json(report_path, report)

    def check_pause():
        if pause and pause.is_set():
            raise DownloadPaused('已暂停下载。')

    for index, source in enumerate(urls):
        if pause and pause.is_set():
            rows.extend({'input': pending, 'status': 'paused'} for pending in urls[index:])
            break
        if stop and stop.is_set():
            rows.extend({'input': pending, 'status': 'cancelled'} for pending in urls[index:])
            break
        if index:
            if stop:
                stop.wait(settings.interval)
            else:
                time.sleep(settings.interval)
            if stop and stop.is_set():
                rows.extend({'input': pending, 'status': 'cancelled'} for pending in urls[index:])
                break
        row = {'input': source, 'status': 'processing'}
        rows.append(row)
        atomic_json(report_path, report)
        download_date = local_download_date()
        if progress_emit:
            progress_emit({'stage': 'extracting', 'index': index + 1, 'count': len(urls), 'url': source})
        emit(f'[{index + 1}/{len(urls)}] {source}')
        try:
            check_pause()
            request_settings = settings_for_url(settings, source)
            validate_settings(request_settings)
            url = resolve_short(source, request_settings.proxy)
            check_pause()
            if url in resolved_seen:
                row.update(status='duplicate', url=url)
                atomic_json(report_path, report)
                continue
            resolved_seen.add(url)
            platform = validate_host(url)
            completed_files = []
            validated_outputs = set()
            target = None
            marker_path = None
            staging = None
            strict = settings.minimum_quality and settings.quality_policy != 'best'
            quality_hold = None
            last_progress = [0.0, None, None]

            def check_quality(fmt, label):
                if not settings.minimum_quality:
                    return
                row.update(selected_quality=resolution(fmt), minimum_quality=settings.minimum_quality)
                if row['selected_quality'] < settings.minimum_quality:
                    reason = f'{label}为{quality_label(fmt)}，未达到最低要求 {settings.minimum_quality}p。'
                    if strict:
                        raise QualityHold(reason)
                    row['hint'] = reason + '已允许按可用画质下载。'
                    emit(row['hint'])

            def progress(data):
                check_pause()
                now = time.monotonic()
                mode = data.get('collector_transfer_mode', 'ordinary')
                filename = Path(data.get('filename') or '').name
                if (now - last_progress[0] >= 0.15 or data['status'] == 'finished'
                        or mode != last_progress[1] or filename != last_progress[2]):
                    last_progress[0] = now
                    last_progress[1:] = [mode, filename]
                    total = data.get('total_bytes') or data.get('total_bytes_estimate')
                    done = data.get('downloaded_bytes', 0)
                    if progress_emit:
                        progress_emit({'stage': 'downloading', 'downloaded': done, 'total': total,
                                       'speed': data.get('speed'), 'eta': data.get('eta'),
                                       'filename': filename,
                                       'collector_transfer_mode': mode,
                                       'collector_segments': data.get('collector_segments', []) if mode == 'segmented' else [],
                                       'index': index + 1, 'count': len(urls)})
                    else:
                        emit(f'下载进度：{done / total:.0%}' if total else f'已接收 {done / 1048576:.1f} MB')

            def postprocess(data):
                check_pause()
                if progress_emit:
                    progress_emit({'stage': 'processing', 'processor': data.get('postprocessor'),
                                   'index': index + 1, 'count': len(urls)})

            def encoding_status(stage, detail):
                check_pause()
                if progress_emit:
                    progress_emit({'stage': stage, 'detail': detail,
                                   'processor': 'EditingCompatibleMP4',
                                   'index': index + 1, 'count': len(urls)})
                else:
                    emit(detail)

            def validate_converted_file(path):
                # Validate before the converter commits over the downloaded
                # source. Its successful final path is then tracked separately.
                check_pause()
                validate_media(path, ffmpeg)
                check_pause()

            def verify_completed_file(path):
                nonlocal quality_hold
                check_pause()
                actual = Path(path).resolve()
                expected = staging / 'media.mp4' if staging is not None else target.media if target else None
                if actual != expected:
                    raise RuntimeError('下载文件与该视频的保存位置不一致，无法确认下载结果。')
                marker = marker_path or validation_marker(path)
                # Every completed transport must be verified before yt-dlp can
                # record success in its archive. Converted outputs were already
                # decoded before their atomic commit, so avoid decoding twice.
                if str(actual) not in validated_outputs:
                    marker.touch(exist_ok=True)
                    emit('正在校验最终视频的音画完整性，请稍候。')
                    if progress_emit:
                        progress_emit({'stage': 'verifying', 'index': index + 1, 'count': len(urls)})
                    try:
                        validate_media(path, ffmpeg)
                    except MediaValidationError as exc:
                        raise RuntimeError(f'{exc} 文件已保留，请检查后选择重新下载。') from exc
                check_pause()
                if strict:
                    from compatibility_encoder import probe_media
                    try:
                        check_quality(probe_media(actual, ffmpeg, check_pause), '成片画质')
                    except QualityHold as exc:
                        # Do not reuse a mislabeled file on a future attempt. Keep
                        # the verified bytes in the private transfer cache.
                        if actual.parent != staging or staging.resolve() != staging:
                            raise ValueError('暂存目录发生变化，请检查数据目录。') from exc
                        publish_media(actual, staging / f'below-{uuid.uuid4().hex}.mp4', check_pause)
                        marker.unlink(missing_ok=True)
                        quality_hold = exc
                        raise
                if staging is not None:
                    if target.directory.resolve() != target.directory:
                        raise ValueError('视频保存目录包含指向其他位置的链接。')
                    publish_media(actual, target.media, check_pause)
                    actual = target.media
                marker.unlink(missing_ok=True)
                completed_files.append(str(actual))
                # Commit the final file before yt-dlp appends the archive entry.
                # An interruption between those writes can still restore history.
                row.update(status='downloaded', files=completed_files, confirmed_files=completed_files)
                atomic_json(report_path, report)
                emit('最终视频音画校验通过。')

            options = {
                'noplaylist': True, 'playlistend': 1, 'ignoreerrors': False,
                'skip_unavailable_fragments': False, 'continuedl': True,
                'overwrites': False, 'retries': 3, 'fragment_retries': 3,
                'socket_timeout': 20, 'concurrent_fragment_downloads': 1,
                'collector_segmented': True,
                'collector_segment_workers': settings.segment_workers,
                'format': f'bv{cap}+ba/b{cap}' if ffmpeg else f'b{cap}',
                'format_sort': ['res', 'ext:mp4:m4a'],
                'merge_output_format': 'mp4/mkv', 'final_ext': 'mp4',
                'windowsfilenames': True, 'quiet': True, 'noprogress': True,
                'logger': Logger(emit), 'progress_hooks': [progress], 'postprocessor_hooks': [postprocess],
                'post_hooks': [verify_completed_file], 'js_runtimes': runtimes,
                'cachedir': str(paths.cache / 'extractor' if managed else paths.cache),
                'collector_force_download': settings.force_download,
                'collector_check_pause': check_pause,
                'collector_validated_outputs': validated_outputs,
                'collector_encoding_status': encoding_status,
                'collector_validate_converted': validate_converted_file,
            }
            if request_settings.output_profile == 'editing':
                from format_preferences import format_options
                options.update(format_options(settings.quality, 'editing', ffmpeg_available=bool(ffmpeg)))
            elif settings.minimum_quality and ffmpeg:
                options['format'] = f'bv*{cap}+ba/b{cap}/bv{cap}'
            if request_settings.cookies:
                options['cookiefile'] = request_settings.cookies
            if request_settings.proxy:
                options['proxy'] = request_settings.proxy
            if ffmpeg:
                options['ffmpeg_location'] = ffmpeg
            if settings.clip_range:
                start, end = settings.clip_range
                options.update(download_ranges=lambda *_: [{'start_time': start, 'end_time': end}],
                               force_keyframes_at_cuts=True, collector_segmented=False,
                               collector_force_download=True)
            elif settings.download:
                options['download_archive'] = str(paths.archive)
            def prepare_downloader(ydl):
                if historical_archive:
                    ydl.archive.update(historical_archive)
                if request_settings.output_profile == 'editing':
                    from format_preferences import configure_format_selection
                    configure_format_selection(ydl, settings.quality, 'editing')
                if settings.download:
                    if request_settings.output_profile == 'editing':
                        from compatibility_encoder import EditingCompatibleMP4PP
                        ydl.add_post_processor(EditingCompatibleMP4PP(
                            ydl, hardware_encoding=request_settings.hardware_encoding))
                    else:
                        ydl.add_post_processor(EnsureMP4PP(ydl))
            from youtube_auth import extracted_video
            # Refresh only during information extraction, before any transfer.
            with extracted_video(VideoDownloader, options, url, request_settings, emit,
                                 prepare=prepare_downloader, check=check_pause) as (ydl, info):
                check_pause()
                # yt-dlp 可在真正提取信息之前命中归档并返回 None。
                # 只把已确认的归档命中视为跳过，普通空结果仍应报错。
                if info is None and ydl.archived_info:
                    info = ydl.archived_info
                check_video(info)
                if settings.clip_range:
                    length = info.get('duration')
                    if not isinstance(length, (int, float)) or not math.isfinite(length) or end > length:
                        raise ValueError('时间超出视频时长，或站点未提供时长。')
                video_id = str(info['id'])
                row.update(url=url, title=info.get('title'), video_id=video_id, platform=platform)
                if settings.download and ydl.in_download_archive(info):
                    if managed:
                        previous = find_download(output, platform, video_id, url,
                                                 data_roots=(paths.data_dir, *settings.history_data_directories),
                                                 legacy_video_roots=settings.legacy_video_directories)
                    else:
                        previous = find_download(output, platform, video_id, url)
                    if previous:
                        for field in ('files', 'confirmed_files', 'directory', 'download_date',
                                      'output_layout', 'media_filename', 'video_root'):
                            if previous.get(field):
                                row[field] = previous[field]
                        row['title'] = previous.get('title') or row['title']
                    if previous and previous.get('availability') == 'available':
                        row['status'] = 'skipped_archive'
                        row['hint'] = '此前已下载，未重复下载；可定位原文件，或选择重新下载。'
                        emit('此前已下载，原文件：' + str(row.get('directory') or row.get('files', [''])[0]))
                    else:
                        row['status'] = 'missing_file'
                        row['hint'] = '已有下载记录，但原位置未找到完整视频；请查看下载历史，或选择“重新下载”。'
                        emit(row['hint'])
                else:
                    metadata = metadata_path = None

                    def prepare_destination(selected):
                        nonlocal target, staging, marker_path, metadata, metadata_path
                        check_pause()
                        if settings.clip_range:
                            # Range downloads re-encode at the cut before the MP4
                            # postprocessor can inspect the original colour space.
                            formats = selected.get('requested_formats') or [selected]
                            if any(str(fmt.get('dynamic_range') or '').upper().startswith(
                                    ('HDR', 'HLG', 'DV', 'DOLBY VISION')) for fmt in formats):
                                raise ValueError('暂不支持截取 HDR 片段，请选择普通动态范围的视频。')
                        named = info
                        if settings.download:
                            check_quality(selected, '可用画质')
                        if settings.filename_template != DEFAULT_TEMPLATE:
                            fmt = selected if settings.download else estimate(
                                {'plans': plans_for(info)}, settings.quality, settings.output_profile) or info
                            stem = render_name(settings.filename_template, info, platform, download_date, fmt)
                            named = dict(info, _collector_stem=stem)
                        target = select_video_target(paths, platform, named, download_date, layout, force_download_id)
                        row.update(directory=str(target.directory), download_date=target.day,
                                   output_layout=layout, filename_stem=target.stem, metadata_only=not settings.download,
                                   video_root=str(output))
                        if force_download_id:
                            row['force_download_id'] = force_download_id
                        if settings.download:
                            row['media_filename'] = target.media.name
                            if target.media.is_symlink():
                                raise ValueError('目标视频文件是链接，请检查下载目录后重试。')
                            if managed or strict:
                                staging = target.staging_directory(paths)
                                ydl.params['outtmpl']['default'] = video_filename_template(staging, 'media', selected)
                                marker_path = validation_marker(staging / 'media.mp4')
                            else:
                                ydl.params['outtmpl']['default'] = video_filename_template(target.directory, target.stem, selected)
                            if staging is None and layout == 'flat':
                                marker_path = target.media.with_name(target.media.name + '.vc-verify-pending')
                            if marker_path is not None:
                                ydl.params['collector_validation_marker'] = marker_path
                            if not managed and not strict:
                                target.directory.mkdir(parents=True, exist_ok=True)
                        atomic_json(report_path, report)
                        metadata = None
                        if settings.save_metadata:
                            metadata_path = target.metadata_path(paths, layout, platform, video_id)
                            previous = metadata_at(metadata_path)
                            if (metadata_path.is_file() and
                                    (str(previous.get('id')) != video_id or previous.get('platform') != platform
                                     or previous.get('force_download_id', force_download_id) != force_download_id)):
                                raise ValueError('元数据文件名已被占用，请检查该文件或选择新的保存位置。')
                            fields = ('id', 'title', 'description', 'uploader', 'uploader_id',
                                      'duration', 'upload_date', 'timestamp', 'view_count',
                                      'like_count', 'comment_count', 'tags', 'thumbnail')
                            metadata = {key: info.get(key) for key in fields}
                            metadata.update(platform=platform, webpage_url=url, download_date=target.day,
                                            collected_at=datetime.now(timezone.utc).isoformat(),
                                            filename_stem=target.stem, output_layout=layout,
                                            video_root=str(output), directory=str(target.directory),
                                            metadata_only=not settings.download, media_confirmed=False,
                                            output_profile=request_settings.output_profile,
                                            hardware_encoding=request_settings.hardware_encoding)
                            if force_download_id:
                                metadata['force_download_id'] = force_download_id
                            if settings.download:
                                metadata['media_filename'] = target.media.name
                            if (previous.get('media_confirmed') is True and previous.get('media_filename') == target.media.name
                                    and previous.get('platform') == platform and str(previous.get('id')) == video_id):
                                # An explicit information refresh does not revoke a prior media confirmation.
                                metadata.update(media_confirmed=True, metadata_only=False, media_filename=target.media.name)
                            elif not settings.download and previous and 'output_layout' not in previous:
                                # Preserve the discovery rules of an existing legacy folder.
                                for field in ('output_layout', 'metadata_only', 'media_confirmed'):
                                    metadata.pop(field)
                            atomic_json(metadata_path, metadata)
                            row['metadata'] = str(metadata_path)
                            atomic_json(report_path, report)

                    needs_stream = settings.clip_range or settings.minimum_quality or any(
                        token in settings.filename_template for token in ('{quality}', '{fps}'))
                    if settings.download and needs_stream:
                        ydl.params['collector_before_transfer'] = prepare_destination
                    else:
                        prepare_destination(info)
                    check_pause()
                    if not settings.download:
                        row['status'] = 'metadata_saved'
                    else:
                        try:
                            selection = prefer_minimum(info, settings.quality, settings.minimum_quality)
                            processed = ydl.process_ie_result(selection, download=True)
                        except Exception:
                            # yt-dlp wraps post-hook exceptions in DownloadError.
                            if quality_hold is not None:
                                raise quality_hold from None
                            raise
                        if not completed_files or not all(Path(p).is_file() and Path(p).suffix.lower() == '.mp4'
                                                          for p in completed_files):
                            raise RuntimeError('下载未产生完整文件，请检查平台限制或格式提示。')
                        row.update(status='downloaded', files=completed_files, confirmed_files=completed_files)
                        if isinstance(processed, dict):
                            # yt-dlp records postprocessor results on the requested
                            # download, which may not be copied back to the top level.
                            processed_media = next((item for item in processed.get('requested_downloads', [])
                                                    if isinstance(item, dict) and 'output_profile' in item), processed)
                            for name in ('output_profile', 'output_video_encoder', 'output_audio_encoder',
                                         'output_video_codec', 'output_audio_codec', 'output_pix_fmt',
                                         'output_width', 'output_height', 'output_hardware_encoding',
                                         'output_color_transfer'):
                                if name in processed_media:
                                    row[name] = processed_media[name]
                                    if metadata is not None:
                                        metadata[name] = processed_media[name]
                        if metadata is not None:
                            metadata.update(media_confirmed=True, media_filename=Path(completed_files[0]).name)
                            try:
                                atomic_json(metadata_path, metadata)
                            except OSError as exc:
                                emit('视频已通过校验，更新元数据失败：' + redact_sensitive(str(exc)))
                        if staging is not None:
                            try:
                                staging.rmdir()
                            except OSError:
                                # Never remove another process's files or unknown
                                # interrupted material from the data directory.
                                pass
                        if settings.save_cover:
                            from cover_cache import export_cover
                            row['cover_status'] = export_cover(
                                Path(completed_files[0]), paths, row, info, thumbnail_bytes, request_settings.proxy, stop)
                            if row['cover_status'] in ('failed', 'unavailable'):
                                emit('视频已保存，未能保存封面。')
                emit(f"{row['status']}：{row.get('title') or video_id}")
        except QualityHold as exc:
            pending = settings.quality_policy == 'ask'
            row.update(status='quality_pending' if pending else 'quality_skipped',
                       hint=str(exc) + ('请在下载队列确认或跳过。' if pending else '已跳过。'))
            emit(row['hint'])
        except Exception as exc:
            if isinstance(exc, DownloadPaused) or (pause and pause.is_set()):
                row.update(status='paused', hint='已暂停；保留已下载部分，点击“继续下载”重试。')
                emit(row['hint'])
            else:
                message = redact_sensitive(str(exc))
                row.update(status='failed', error=message, hint=error_hint(message))
                emit(f'失败：{message}')
                emit(row['hint'])
        if progress_emit:
            progress_emit({'stage': row['status'], 'index': index + 1, 'count': len(urls),
                           'url': source, 'error': row.get('hint') if row['status'] in ('failed', 'paused') else None,
                           **{field: row.get(field) for field in ('hint', 'files', 'confirmed_files', 'directory', 'title',
                                                                 'download_date', 'platform', 'video_id')}})
        atomic_json(report_path, report)
    report['counts'] = {status: sum(r['status'] == status for r in rows)
                        for status in sorted({r['status'] for r in rows})}
    atomic_json(report_path, report)
    emit('任务报告：' + str(report_path))
    return report


def main(*, persist_log=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('urls', nargs='*', help='视频链接或 B 站 BV 号')
    parser.add_argument('--file', type=Path, help='UTF-8 链接清单')
    parser.add_argument('--download', action='store_true', help='下载视频；默认仅保存信息')
    parser.add_argument('--force-download', action='store_true', help='重新下载一个副本，保留原文件和下载记录')
    parser.add_argument('--output', type=Path, help='视频保存目录，默认使用程序设置')
    parser.add_argument('--data-directory', type=Path, help='元数据、报告和归档目录，默认使用程序设置')
    parser.add_argument('--create-video-folder', action='store_true', help='按日期和视频创建独立文件夹')
    parser.add_argument('--save-cover', action='store_true', help='下载视频时另存同名 JPG 封面')
    parser.add_argument('--no-save-metadata', action='store_false', dest='save_metadata',
                        help='下载视频时不保存元数据，须与 --download 或 --force-download 同用')
    parser.add_argument('--quality', default='1080', help='最大视频高度，例如 360、720、1080，或 best')
    parser.add_argument('--filename-template', default=DEFAULT_TEMPLATE, help='文件名模板，默认 {title}')
    parser.add_argument('--minimum-quality', type=int, choices=tuple(FLOORS), default=0,
                        help='最低画质，按短边判断，0 表示不限')
    parser.add_argument('--quality-policy', choices=('skip', 'best'), default='skip',
                        help='画质不足时跳过，或按上限内最高画质下载')
    parser.add_argument('--segment-workers', type=int, default=4, help='HTTP 下载分段数（1 到 16，1 表示普通下载）')
    parser.add_argument('--output-profile', choices=('editing', 'original'), default='editing',
                        help='输出编码：editing 为 H.264/AAC 剪辑兼容（默认），original 保留原编码')
    parser.add_argument('--hardware-encoding', choices=('auto', 'cpu'), default='auto',
                        help='转码加速：auto 尝试显卡后自动回退 CPU（默认），cpu 仅使用 CPU')
    parser.add_argument('--cookies', help='Netscape 格式 Cookie 文件')
    parser.add_argument('--proxy', help='例如 http://127.0.0.1:7890')
    parser.add_argument('--interval', type=float, default=2)
    parser.add_argument('--ffmpeg', help='FFmpeg 可执行文件或目录')
    parser.add_argument('--node', help='Node.js 可执行文件')
    args = parser.parse_args()
    def run():
        text = '\n'.join(args.urls)
        if args.file:
            text += '\n' + args.file.read_text(encoding='utf-8-sig')
        saved = load_paths()
        paths = PathManager(args.output or saved.video_dir, args.data_directory or saved.data_dir)
        from site_config import load_config
        saved_settings = load_config(paths.settings)
        options = {k: v for k, v in vars(args).items() if k not in ('urls', 'file')}
        options.update(output=paths.video_dir, data_directory=paths.data_dir,
                       legacy_video_directories=tuple(saved_settings.get('history_directories', ())),
                       history_data_directories=tuple(saved_settings.get('history_data_directories', ())))
        settings = Settings(**options)
        if settings.force_download:
            settings.download = True
        if persist_log:
            selected = download_paths(settings)
            selected.ensure(install_dir=ROOT if FROZEN else None)
            log_path = selected.logs / 'cli.log'
            if log_path.is_symlink():
                raise ValueError('命令行日志文件指向其他位置，请检查数据目录。')
            with log_path.open('a', encoding='utf-8') as log:
                with redirect_stdout(log), redirect_stderr(log):
                    return download(settings, text)
        return download(settings, text)

    def download(settings, text):
        try:
            report = collect(text, settings)
        except (ValueError, OSError, ImportError, RuntimeError) as exc:
            print(f'无法启动：{exc}', file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print('已中断；已完成任务的报告已保存。', file=sys.stderr)
            return 130
        return 1 if report['counts'].get('failed') or report['counts'].get('missing_file') else 0
    try:
        return run()
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        print(f'无法启动：{exc}。首次使用请运行 install.bat。', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('已中断；已完成任务的报告已保存。', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
