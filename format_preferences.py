"""Codec preferences that retain the selected resolution and available frame rate.

yt-dlp still performs selection, merging and protocol checks.  The editing
selector only narrows the candidate video streams before delegating to its
native selector, so a progressive AVC stream can compete with split AV1.
"""
from __future__ import annotations

import re


def _height_limit(quality):
    if quality == 'best':
        return None
    if not isinstance(quality, str) or not quality.isdigit() or not 0 < int(quality) <= 32768:
        raise ValueError('清晰度必须是 best 或有效的视频高度。')
    return int(quality)


def format_options(quality, output_profile, ffmpeg_available=True):
    """Return yt-dlp parameters; the original profile retains its exact old options."""
    limit = _height_limit(quality)
    cap = '' if limit is None else f'[height<={limit}]'
    if output_profile == 'original':
        return {'format': f'bv{cap}+ba/b{cap}' if ffmpeg_available else f'b{cap}',
                'format_sort': ['res', 'ext:mp4:m4a']}
    if output_profile != 'editing':
        raise ValueError('输出编码模式无效。')
    return {
        # The star admits progressive video, including native AVC/AAC, instead
        # of selecting a video-only AV1 stream merely because one is available.
        'format': f'bv*{cap}+ba/b{cap}/bv{cap}' if ffmpeg_available else f'b{cap}/bv{cap}',
        'format_sort': ['height', 'res', 'fps', '+vcodec:avc', '+acodec:m4a', 'ext:mp4:m4a'],
        'format_sort_force': True,
    }


def _number(value):
    try:
        value = float(value)
        return value if value >= 0 else 0
    except (ValueError, TypeError):
        return 0


def _aac(codec):
    return bool(re.match(r'^(?:aac(?:\b|\.)|mp4a(?:\b|\.))', str(codec or ''), re.I))


def _native_avc_420(fmt):
    codec = str(fmt.get('vcodec') or '').lower()
    if not re.match(r'^(?:avc[13]?(?:\b|\.)|h\.?264(?:\b|\.))', codec):
        return False
    # Most extractors omit these fields.  Unknown properties remain candidates;
    # the postprocessor inspects the actual file before allowing a no-copy path.
    for name in ('color_depth', 'bit_depth', 'bits_per_raw_sample'):
        if fmt.get(name) is not None and _number(fmt[name]) > 8:
            return False
    pixel_format = fmt.get('pix_fmt') or fmt.get('pixel_format')
    if pixel_format and str(pixel_format).lower() not in ('yuv420p', 'yuvj420p', 'nv12'):
        return False
    chroma = fmt.get('chroma_format') or fmt.get('chroma_subsampling')
    if chroma and str(chroma).replace(':', '') != '420':
        return False
    # The AVC configuration code identifies High10/High422/High444 profiles even
    # when the extractor supplies no explicit bit depth or pixel format.
    profile = re.match(r'^avc[13]\.([0-9a-f]{2})', codec)
    if profile and int(profile[1], 16) not in (66, 77, 88, 100):
        return False
    return True


def configure_format_selection(ydl, quality, output_profile):
    """Bind the editing preference to a freshly created YoutubeDL instance.

    Call after constructing the downloader, before process_ie_result.  This
    does not mutate the extractor response or touch the original profile.
    """
    if output_profile == 'original':
        return
    options = format_options(quality, output_profile)
    limit = _height_limit(quality)
    native = ydl.build_format_selector(ydl.params.get('format') or options['format'])

    def select(context):
        formats = context.get('formats') or []
        videos = [fmt for fmt in formats if fmt.get('vcodec') != 'none'
                  and not fmt.get('has_drm')
                  and (limit is None or fmt.get('height') is not None
                       and 0 < _number(fmt.get('height')) <= limit)]
        if not videos:
            return
        # Preserve maximum dimensions and then maximum FPS before codec preference.
        # Thus 2160p AV1 is not replaced by 1080p AVC, nor 60fps by 30fps.
        height = max(_number(fmt.get('height')) for fmt in videos)
        videos = [fmt for fmt in videos if _number(fmt.get('height')) == height]
        width = max(_number(fmt.get('width')) for fmt in videos)
        videos = [fmt for fmt in videos if _number(fmt.get('width')) == width]
        fps = max(_number(fmt.get('fps')) for fmt in videos)
        videos = [fmt for fmt in videos if _number(fmt.get('fps')) == fps]
        compatible = [fmt for fmt in videos if _native_avc_420(fmt)]
        if compatible:
            videos = compatible
            aac_available = any(fmt.get('vcodec') == 'none' and _aac(fmt.get('acodec'))
                                and not fmt.get('has_drm') for fmt in formats)
            # Prefer a split AVC+AAC pair over progressive AVC+Opus when both
            # retain the same video properties, avoiding needless audio recoding.
            copy_audio = [fmt for fmt in videos if _aac(fmt.get('acodec'))
                          or fmt.get('acodec') == 'none' and aac_available]
            if copy_audio:
                videos = copy_audio
        accepted = {id(fmt) for fmt in videos}
        narrowed = [fmt for fmt in formats if id(fmt) in accepted
                    or fmt.get('vcodec') == 'none']
        ctx = dict(context, formats=narrowed,
                   has_merged_format=any('none' not in (fmt.get('vcodec'), fmt.get('acodec'))
                                         for fmt in narrowed),
                   incomplete_formats=all(fmt.get('vcodec') == 'none' for fmt in narrowed)
                   or all(fmt.get('acodec') == 'none' for fmt in narrowed))
        yield from native(ctx)

    ydl.format_selector = select
