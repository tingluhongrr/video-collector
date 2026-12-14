"""Safe local filenames and estimates from extractor metadata, without media URLs."""
from __future__ import annotations

import math
import re
from string import Formatter

from download_targets import filename_title, truncate_filename
from format_preferences import _aac, _native_avc_420


DEFAULT_TEMPLATE = '{title}'
PRESETS = {
    DEFAULT_TEMPLATE: '仅标题',
    '{author} - {title}': '作者 + 标题',
    '[{platform}] {title}': '平台 + 标题',
    '{date} {title}': '日期 + 标题',
    '{title} [{quality}{fps}]': '标题 + 画质',
}
FIELDS = {'title': '标题', 'author': '作者', 'platform': '平台', 'date': '下载日期',
          'quality': '画质', 'fps': '帧率', 'id': '视频编号'}
PLATFORMS = {'bilibili': 'B站', 'youtube': 'YouTube', 'douyin': '抖音'}
FLOORS = {0: '不限', **{v: f'{v}p' for v in (360, 480, 540, 720, 1080, 1440, 2160, 4320)}}
POLICIES = {'skip': '跳过并提醒', 'best': '下载当前可用的最高画质', 'ask': '等待手动确认'}


def validate_template(template):
    if not isinstance(template, str) or not template.strip() or len(template) > 160:
        raise ValueError('请输入 1 至 160 个字符的文件名模板。')
    if re.search(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f\ud800-\udfff]', template):
        raise ValueError('模板中不能包含路径或 Windows 文件名禁用字符。')
    try:
        parts = list(Formatter().parse(template))
    except ValueError:
        raise ValueError('请检查模板中的花括号是否成对。') from None
    fields = [(name, spec, conversion) for _, name, spec, conversion in parts if name is not None]
    if not fields or any(name not in FIELDS or spec or conversion for name, spec, conversion in fields):
        raise ValueError('请使用下方提供的字段，例如 {author} - {title}。')
    if template.lower().rstrip().endswith('.mp4'):
        raise ValueError('程序会自动添加 .mp4，请删掉模板末尾的扩展名。')
    return template.strip()


def preferences(config):
    try:
        template = validate_template(config.get('filename_template', DEFAULT_TEMPLATE))
    except ValueError:
        template = DEFAULT_TEMPLATE
    minimum = config.get('minimum_quality', 0)
    policy = config.get('quality_policy', 'skip')
    return {'filename_template': template,
            'minimum_quality': minimum if type(minimum) is int and minimum in FLOORS else 0,
            'quality_policy': policy if isinstance(policy, str) and policy in POLICIES else 'skip'}


def positive(value):
    if isinstance(value, bool):
        return 0
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return 0
    return n if math.isfinite(n) and n > 0 else 0


def dimension(value):
    n = positive(value)
    return int(n) if n and n <= 32768 and n.is_integer() else 0


def resolution(fmt):
    """Use the short edge for portrait video as well as landscape."""
    h, w = dimension(fmt.get('height')), dimension(fmt.get('width'))
    return min(h, w) if w else h


def quality_label(fmt):
    value = resolution(fmt)
    return f'{value}p' if value else '画质未知'


def prefer_minimum(info, quality, minimum):
    """Don't let a low split stream outrank a suitable progressive one."""
    formats = info.get('formats')
    if not minimum or not isinstance(formats, (list, tuple)):
        return info
    cap = 32768 if quality == 'best' else dimension(quality)
    eligible = [fmt for fmt in formats if isinstance(fmt, dict) and not fmt.get('has_drm')
                and fmt.get('vcodec') != 'none' and resolution(fmt) >= minimum
                and dimension(fmt.get('height')) <= cap]
    if not eligible:
        # Still select the best available stream for a useful decision prompt.
        return info
    audio = [fmt for fmt in formats if isinstance(fmt, dict) and fmt.get('vcodec') == 'none']
    return dict(info, formats=audio + eligible)


def render_name(template, info, platform, day, fmt, *, budget=180):
    template = validate_template(template)
    rate = positive(fmt.get('fps'))
    name = template.format(
        title=info.get('title') or '未命名视频', author=info.get('uploader') or info.get('channel') or '未知作者',
        platform=PLATFORMS.get(platform, platform or '未知平台'), date=day, id=info.get('id') or '未知编号',
        quality={2160: '4K', 4320: '8K'}.get(resolution(fmt), quality_label(fmt)),
        fps=f'{round(rate)}FPS' if 0.5 <= rate <= 1000 else '')
    return truncate_filename(filename_title(name), budget)


def _bytes(fmt, duration):
    for key in ('filesize', 'filesize_approx'):
        value = positive(fmt.get(key))
        if 1 <= value <= 2**63 - 1:
            return int(value)
    bitrate = positive(fmt.get('tbr')) or positive(fmt.get('abr' if fmt.get('vcodec') == 'none' else 'vbr'))
    estimate = bitrate * 1000 * duration / 8
    return round(estimate) if 1 <= estimate <= 2**63 - 1 else None


def _estimate(video, audio, duration, profile):
    split = video.get('acodec') == 'none'
    track = audio if split else video
    n = _bytes(video, duration)
    if split and audio:
        extra = _bytes(audio, duration)
        n = n + extra if n and extra else None
    transcode = False
    if profile == 'editing':
        if (video.get('vcodec') and not _native_avc_420(video)
                or track and track.get('acodec') and not _aac(track['acodec'])):
            transcode = True
        elif not video.get('vcodec') or track and not track.get('acodec'):
            transcode = None
    return {'height': dimension(video.get('height')), 'width': dimension(video.get('width')),
            'fps': positive(video.get('fps')), 'bytes': n, 'transcode': transcode}


def plans_for(info):
    """Estimate each resolution for both output modes, using no extra requests."""
    formats = info.get('formats') or [info]
    if not isinstance(formats, (tuple, list)):
        return {}
    groups, audios = {}, []
    for fmt in formats:
        if not isinstance(fmt, dict) or fmt.get('has_drm'):
            continue
        if fmt.get('vcodec') == 'none':
            if fmt.get('acodec') != 'none':
                audios.append(fmt)
        elif height := dimension(fmt.get('height')):
            groups.setdefault(height, []).append(fmt)
    duration = positive(info.get('duration'))
    plans = {}
    for profile in ('editing', 'original'):
        editing = profile == 'editing'
        audio = max(audios, key=lambda f: (editing and _aac(f.get('acodec')),
                                           positive(f.get('abr')) or positive(f.get('tbr'))), default=None)

        def rank(fmt):
            split = fmt.get('acodec') == 'none'
            compatible = _native_avc_420(fmt)
            copy_audio = bool(_aac((audio or {}).get('acodec') if split else fmt.get('acodec')))
            return (not editing and bool(split and audio), dimension(fmt.get('width')),
                    positive(fmt.get('fps')), editing and compatible, editing and compatible and copy_audio,
                    positive(fmt.get('tbr')) or positive(fmt.get('vbr')))

        plans[profile] = [_estimate(max(group, key=rank), audio, duration, profile)
                          for _, group in sorted(groups.items(), reverse=True)]
    return plans


def estimate(preview, quality, profile):
    limit = 32768 if quality == 'best' else dimension(quality)
    choices = (preview.get('plans') or {}).get(profile) or preview.get('qualities') or ()
    return max((fmt for fmt in choices if 0 < dimension(fmt.get('height')) <= limit),
               key=lambda f: dimension(f['height']), default={})


def totals(items, config):
    """Separate partial and unknown totals, and exclude items the policy would hold."""
    count = known = size = convert = uncertain = held = 0
    minimum = config.get('minimum_quality', 0)
    for item in items:
        result = item.get('download_result') or {}
        if (not item.get('preview') or item.get('duplicate_of')
                or result.get('status') in ('downloaded', 'skipped_archive') and result.get('confirmed_files')):
            continue
        count += 1
        fmt = estimate(item['preview'], item.get('quality', 'best'), config.get('output_profile', 'editing'))
        if minimum and resolution(fmt) < minimum and config.get('quality_policy') != 'best':
            held += 1
            continue
        if fmt.get('bytes'):
            size += fmt['bytes']
            known += 1
        if fmt.get('transcode') is True:
            convert += 1
        elif fmt.get('transcode') is None:
            uncertain += 1
    return dict(count=count, size=size, unknown=count - held - known, convert=convert,
                uncertain=uncertain, held=held)
