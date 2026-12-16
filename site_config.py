"""站点配置与按域名隔离的本地 Cookie 存储。"""
import copy
import json
import uuid
from localization import PREFERENCES
from datetime import datetime, timezone
from pathlib import Path
from persistence import atomic_json
from download_plan import preferences as plan_preferences

SITES = {'bilibili': '哔哩哔哩', 'youtube': 'YouTube', 'douyin': '抖音'}
DOMAINS = {'bilibili': ('bilibili.com', 'b23.tv'),
           'youtube': ('youtube.com', 'youtu.be', 'google.com'),
           'douyin': ('douyin.com', 'iesdouyin.com')}
BROWSERS = ('chrome', 'edge', 'firefox')
THEMES = ('light', 'dark', 'system')
DENSITIES = ('compact', 'standard', 'spacious')
APPEARANCE_MOTIONS = ('system', 'full', 'reduced')
APPEARANCE_MATERIALS = ('auto', 'solid')
DEFAULT_APPEARANCE = {
    'density': 'standard', 'scale': 100, 'motion': 'system', 'material': 'auto',
}
DEFAULT_WINDOW = {'x': None, 'y': None, 'width': 1200, 'height': 800, 'maximized': False}
DEFAULT_LAYOUT = {
    'sidebar_collapsed': False, 'sidebar_width': 200,
    'workspace_left_percent': 53, 'preview_height': 245,
    'progress_height': 92, 'progress_collapsed': False,
}
DEFAULT_FILE_PREFERENCES = {'create_video_folder': False, 'save_metadata': True, 'save_cover': True}


def appearance_preferences(saved):
    """Read the fields independently so older or partially invalid settings still work."""
    appearance = DEFAULT_APPEARANCE.copy()
    if not isinstance(saved, dict):
        return appearance
    for key, choices in (('density', DENSITIES), ('motion', APPEARANCE_MOTIONS),
                         ('material', APPEARANCE_MATERIALS)):
        value = saved.get(key)
        if value in choices:
            appearance[key] = value
    scale = saved.get('scale')
    if type(scale) is int and 80 <= scale <= 150 and scale % 5 == 0:
        appearance['scale'] = scale
    return appearance


def layout_preferences(saved):
    """Validate saved logical sizes and split proportions independently."""
    layout = DEFAULT_LAYOUT.copy()
    if isinstance(saved, dict):
        for key in ('sidebar_collapsed', 'progress_collapsed'):
            if type(saved.get(key)) is bool:
                layout[key] = saved[key]
        for key, (low, high) in {
            'sidebar_width': (150, 360),
            'workspace_left_percent': (25, 75),
            'preview_height': (80, 1000),
            'progress_height': (75, 500),
        }.items():
            value = saved.get(key)
            if type(value) is int and low <= value <= high:
                layout[key] = value
    return layout


def download_file_preferences(saved):
    """Read the independent file choices in legacy or current settings."""
    return {
        key: saved[key] if type(saved.get(key)) is bool else default
        for key, default in DEFAULT_FILE_PREFERENCES.items()
    }


class BrowserCookieError(RuntimeError):
    """An actionable browser error that never contains cookie data or paths."""


def youtube_refresh_config(profile):
    browser = profile.get('cookie_browser', 'chrome')
    browser = browser if browser in BROWSERS else 'chrome'
    directory = profile.get('browser_profile', '')
    return {'cookie_browser': browser,
            'browser_profile': directory.strip() if isinstance(directory, str) else '',
            'cookie_auto_refresh': profile.get('cookie_auto_refresh') is True}


def default_config():
    sites = {name: {'cookies': '', 'proxy': ''} for name in SITES}
    sites['youtube'].update(youtube_refresh_config({}))
    return {'sites': sites, 'update_proxy': '', 'ui_language': 'default',
            'theme': 'light', 'appearance': DEFAULT_APPEARANCE.copy(), 'window': DEFAULT_WINDOW.copy(),
            'layout': DEFAULT_LAYOUT.copy(),
            'completion_notifications': True,
            'clipboard_links': False, 'tray_after_download': False, 'floating_ball': False,
            'default_quality': '1080', 'download_presets': {},
            'output_directory': '', 'history_directories': [], 'history_data_directories': [], 'segment_workers': 4,
            'output_profile': 'editing', 'hardware_encoding': 'auto',
            **DEFAULT_FILE_PREFERENCES, **plan_preferences({})}


def directory_preference(value):
    """只接受有效路径字符串；目录可以在第一次下载时创建。"""
    if not isinstance(value, str):
        return ''
    value = value.strip()
    if not value or any(ord(char) < 32 or char in '<>"|?*' for char in value):
        return ''
    # Windows 盘符以外的位置不能包含冒号。
    if ':' in value[2:] or (':' in value and not (len(value) > 1 and value[0].isalpha() and value[1] == ':')):
        return ''
    return value


def load_config(path):
    config = default_config()
    try:
        saved = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, TypeError):
        return config
    if not isinstance(saved, dict):
        return config

    sites = saved.get('sites')
    if isinstance(sites, dict):
        for name in SITES:
            profile = sites.get(name)
            if not isinstance(profile, dict):
                continue
            config['sites'][name] = {key: str(profile.get(key) or '') for key in ('cookies', 'proxy')}
            if name == 'youtube':
                config['sites'][name].update(youtube_refresh_config(profile))
    config['update_proxy'] = str(saved.get('update_proxy') or '')
    if saved.get('ui_language') in PREFERENCES:
        config['ui_language'] = saved['ui_language']
    if saved.get('theme') in THEMES:
        config['theme'] = saved['theme']
    config['appearance'] = appearance_preferences(saved.get('appearance'))
    window = saved.get('window')
    if isinstance(window, dict):
        for key in ('x', 'y'):
            value = window.get(key)
            if type(value) is int and -1000000 <= value <= 1000000:
                config['window'][key] = value
        for key in ('width', 'height'):
            value = window.get(key)
            if type(value) is int and 1 <= value <= 65535:
                config['window'][key] = value
        if isinstance(window.get('maximized'), bool):
            config['window']['maximized'] = window['maximized']
    config['layout'] = layout_preferences(saved.get('layout'))
    config.update(download_file_preferences(saved))
    config.update(plan_preferences(saved))
    from download_presets import custom_presets, QUALITIES
    config['download_presets'] = custom_presets(saved.get('download_presets'))
    if saved.get('default_quality') in QUALITIES:
        config['default_quality'] = saved['default_quality']
    for key in ('completion_notifications', 'clipboard_links', 'tray_after_download', 'floating_ball'):
        if isinstance(saved.get(key), bool):
            config[key] = saved[key]
    workers = saved.get('segment_workers')
    if type(workers) is int and 1 <= workers <= 16:
        config['segment_workers'] = workers
    if saved.get('output_profile') in ('editing', 'original'):
        config['output_profile'] = saved['output_profile']
    if saved.get('hardware_encoding') in ('auto', 'cpu'):
        config['hardware_encoding'] = saved['hardware_encoding']
    config['output_directory'] = directory_preference(saved.get('output_directory'))
    for field in ('history_directories', 'history_data_directories'):
        directories = saved.get(field)
        if not isinstance(directories, list):
            continue
        seen = set()
        for value in directories:
            directory = directory_preference(value)
            key = str(Path(directory)).casefold() if directory else ''
            if key and key not in seen:
                config[field].append(directory)
                seen.add(key)
    return config


def save_config(path, config):
    atomic_json(path, config)


def managed_config(paths, installation):
    """Read old preferences once while keeping the legacy media root discoverable."""
    from path_manager import PathManager, legacy_default_output

    old = PathManager.legacy(installation)
    first_use = not paths.settings.is_file()
    config = load_config(old.settings if first_use else paths.settings)
    if first_use and config['output_directory']:
        roots = config['history_directories']
        previous = config['output_directory']
        if previous not in roots:
            roots.append(previous)
    fallback = legacy_default_output()
    if fallback.is_dir() and str(fallback) not in config['history_directories']:
        config['history_directories'].append(str(fallback))
    config['output_directory'] = str(paths.video_dir)
    return config


def belongs_to_site(domain, site):
    host = domain.lstrip('.').lower()
    return any(host == suffix or host.endswith('.' + suffix) for suffix in DOMAINS[site])


def store_cookies(jar, directory, site, source):
    from yt_dlp.cookies import YoutubeDLCookieJar
    from cookie_validation import save_cookie_jar
    if site not in SITES:
        raise ValueError('不支持的站点。')
    selected = YoutubeDLCookieJar()
    for cookie in jar:
        if belongs_to_site(cookie.domain, site) and not cookie.is_expired():
            selected.set_cookie(copy.copy(cookie))
    if not len(selected):
        raise ValueError(f'没有找到 {SITES[site]} 的有效 Cookie。请先在所选浏览器打开该站点并登录，或重新导出 cookies.txt。')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{site}.cookies.txt'
    temp = directory / f'{site}-{uuid.uuid4().hex}.tmp'
    save_cookie_jar(selected, temp)
    temp.replace(path)
    info = {'count': len(selected), 'source': source, 'updated_at': datetime.now(timezone.utc).isoformat()}
    save_config(directory / f'{site}.status.json', info)
    return {'path': str(path.resolve()), **info}


def import_cookies(path, directory, site):
    from cookie_validation import safe_cookie_jar
    jar = safe_cookie_jar(path)
    return store_cookies(jar, directory, site, 'cookies.txt')


def browser_cookie_jar(browser, site, profile=None, *, require_login=False):
    """Read a browser once, then keep only this site's nonexpired entries."""
    from yt_dlp.cookies import extract_cookies_from_browser
    from yt_dlp.cookies import YoutubeDLCookieJar
    if browser not in BROWSERS or site not in SITES:
        raise ValueError('不支持的浏览器。')
    # 不把浏览器 Cookie、密钥或个人路径输出到日志；只返回目标站点条数。
    class QuietLogger:
        def __init__(self): self.copy_failed = False
        def debug(self, *args, **kwargs): pass
        def info(self, *args, **kwargs): pass
        def warning(self, *args, **kwargs): pass
        def error(self, message, *args, **kwargs):
            self.copy_failed |= 'could not copy' in str(message).lower()
        def progress_bar(self, *args, **kwargs):
            return None
    logger = QuietLogger()
    try:
        jar = extract_cookies_from_browser(browser, profile=profile or None, logger=logger)
    except Exception:
        if logger.copy_failed:
            raise BrowserCookieError(f'{browser.title()} 的 Cookie 数据库无法读取，可能正被占用。请手动完全退出该浏览器后重试；原 Cookie 已保留。') from None
        raise BrowserCookieError(f'{browser.title()} 登录信息读取失败。请确认浏览器和配置目录正确；若受系统加密限制，请导入 cookies.txt，或使用 Firefox。原 Cookie 已保留。') from None
    selected = YoutubeDLCookieJar()
    for entry in jar:
        if belongs_to_site(entry.domain, site) and not entry.is_expired():
            selected.set_cookie(copy.copy(entry))
    login_names = {'SID', 'SAPISID', '__Secure-1PAPISID', '__Secure-3PAPISID', '__Secure-1PSID', '__Secure-3PSID'}
    if not len(selected) or (require_login and not any(c.name in login_names for c in selected)):
        raise BrowserCookieError(f'没有读到 {browser.title()} 中可用的 {SITES[site]} 登录信息。请确认选对账号并在浏览器登录；读取受加密限制时请导入 cookies.txt。原 Cookie 已保留。')
    return selected


def read_browser_cookies(browser, directory, site, profile=None):
    jar = browser_cookie_jar(browser, site, profile)
    return store_cookies(jar, directory, site, browser)
