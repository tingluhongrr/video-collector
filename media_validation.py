"""Decode completed media before treating a download as successful."""
from __future__ import annotations

import subprocess
from pathlib import Path


class MediaValidationError(RuntimeError):
    """The finished media could not be read and decoded successfully."""


def validate_media(path, ffmpeg):
    """Decode video and audio streams. This does not authenticate source bytes."""
    media = Path(path)
    if not media.is_file():
        raise MediaValidationError(f'校验失败：视频文件不存在：{media}')
    if media.stat().st_size == 0:
        raise MediaValidationError(f'校验失败：视频文件为空：{media}')
    if not ffmpeg:
        raise MediaValidationError('校验失败：找不到 FFmpeg，无法检查视频。')

    # Uppercase V excludes attached cover pictures. Audio is optional, but all
    # audio streams, when present, must decode successfully.
    command = [str(ffmpeg), '-nostdin', '-hide_banner', '-v', 'error',
               '-xerror', '-err_detect', 'explode', '-i', str(media),
               '-map', '0:V', '-map', '0:a?', '-f', 'null', '-']
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                encoding='utf-8', errors='replace',
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                                check=False)
    except OSError as exc:
        raise MediaValidationError(f'校验失败：无法启动 FFmpeg：{exc}') from exc
    if result.returncode:
        detail = ' '.join((result.stderr or '').split())[:800]
        raise MediaValidationError('校验失败：视频或音频无法完整解码。'
                                   + (f' FFmpeg：{detail}' if detail else ''))
