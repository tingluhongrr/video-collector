"""Real bundled-FFmpeg encoding diagnostic used by the standalone release."""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path


def run_encoding_selftest(work_dir):
    """Generate SDR AV1/AAC, verify auto hardware and CPU H.264/AAC paths.

    Hardware use is reported, not required: machines without a usable encoder
    must still pass through the supported automatic CPU fallback.
    """
    from imageio_ffmpeg import get_ffmpeg_exe
    from yt_dlp import YoutubeDL

    from collector import find_ffmpeg
    from compatibility_encoder import EditingCompatibleMP4PP, probe_media
    from media_validation import validate_media

    # Explicit resolution guarantees this test exercises the packaged executable
    # rather than an unrelated FFmpeg/ffprobe installed on the machine's PATH.
    ffmpeg = find_ffmpeg(get_ffmpeg_exe())
    if not ffmpeg:
        raise RuntimeError('编码自检无法找到内置 FFmpeg。')
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='vc-encoding-check-', dir=work_dir) as temporary:
        directory = Path(temporary)
        source = directory / 'source-av1.mp4'
        command = [ffmpeg, '-nostdin', '-hide_banner', '-loglevel', 'error',
                   '-f', 'lavfi', '-i', 'testsrc2=size=160x96:rate=10',
                   '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '0.6',
                   '-c:v', 'libaom-av1', '-cpu-used', '8', '-crf', '35', '-b:v', '0',
                   '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(source)]
        generated = subprocess.run(command, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                   encoding='utf-8', errors='replace',
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if generated.returncode:
            raise RuntimeError('编码自检无法生成 AV1 测试片段：' + ' '.join(generated.stderr.split())[-700:])
        initial = probe_media(source, ffmpeg)
        if initial['video_codec'] != 'av1' or initial['audio_codec'] != 'aac':
            raise RuntimeError('编码自检未生成实际 AV1 / AAC 测试片段。')
        original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        outputs = {}
        for mode in ('auto', 'cpu'):
            working = directory / f'converted-{mode}.mp4'
            shutil.copyfile(source, working)
            logs = []
            class Logger:
                def debug(self, message): logs.append(str(message))
                def warning(self, message): logs.append(str(message))
                def error(self, message): logs.append(str(message))
            with YoutubeDL({'quiet': True, 'noprogress': True, 'ffmpeg_location': ffmpeg,
                            'logger': Logger()}) as downloader:
                _, info = EditingCompatibleMP4PP(downloader, hardware_encoding=mode).run(
                    {'filepath': str(working), 'ext': 'mp4'})
            result = probe_media(working, ffmpeg)
            if result['video_codec'] != 'h264' or result['pixel_format'] != 'yuv420p' or result['audio_codec'] != 'aac':
                raise RuntimeError(f'{mode} 输出未达到 H.264 4:2:0 / AAC 兼容要求。')
            if (result['width'], result['height']) != (160, 96):
                raise RuntimeError(f'{mode} 输出画面尺寸不一致。')
            validate_media(working, ffmpeg)
            outputs[mode] = {'video_codec': result['video_codec'], 'audio_codec': result['audio_codec'],
                             'pixel_format': result['pixel_format'], 'width': result['width'], 'height': result['height'],
                             'video_encoder': info['output_video_encoder'],
                             'audio_encoder': info['output_audio_encoder'],
                             'hardware_used': info['output_hardware_encoding'], 'media_decode': 'ok',
                             'logs': logs[-12:]}
        if outputs['cpu']['video_encoder'] != 'libx264' or outputs['cpu']['hardware_used']:
            raise RuntimeError('强制 CPU 编码自检没有使用 libx264。')
        if hashlib.sha256(source.read_bytes()).hexdigest() != original_hash:
            raise RuntimeError('编码自检的原始样本被修改。')
        return {'ok': True, 'ffmpeg': str(ffmpeg), 'source_video_codec': initial['video_codec'],
                'source_audio_codec': initial['audio_codec'], 'source_sha256': original_hash,
                'source_preserved': True, 'auto': outputs['auto'], 'cpu': outputs['cpu']}
