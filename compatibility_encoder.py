"""Editing-compatible MP4 output with optional, verified hardware encoding.

Only the downloaded media is inspected.  ffprobe is deliberately not required:
the standalone app bundles FFmpeg but does not bundle a separate ffprobe.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from pathlib import Path

from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
from yt_dlp.utils import PostProcessingError


HARDWARE_ENCODERS = ('h264_nvenc', 'h264_qsv', 'h264_amf')
COMPATIBLE_PIXEL_FORMATS = ('yuv420p', 'yuvj420p')
HDR_TRANSFERS = ('smpte2084', 'arib-std-b67')


def _colour_transfer(line):
    """Read explicit FFmpeg colour-transfer names from the actual stream line."""
    text = line.lower()
    if re.search(r'\b(?:smpte-?2084|pq)\b', text):
        return 'smpte2084'
    if re.search(r'\b(?:arib-std-b67|hlg)\b', text):
        return 'arib-std-b67'
    # FFmpeg combines matrix/primaries/transfer as e.g.
    # bt2020nc/bt2020/bt709.  Do not confuse the primaries with the transfer.
    if match := re.search(r'\b[a-z0-9-]+/[a-z0-9-]+/([a-z0-9-]+)\b', text):
        return match[1]
    if re.search(r'\bbt709\b', text):
        return 'bt709'
    return None


def _run_process(command, check_pause=None, *, timeout=None):
    """Drain both pipes while allowing the download worker to notice a pause.

    A pause exception is intentionally not wrapped as a conversion error.  The
    existing download state machine must receive its original DownloadPaused.
    """
    import time

    if check_pause:
        check_pause()
    try:
        process = subprocess.Popen(
            list(map(str, command)), stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding='utf-8', errors='replace',
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError as exc:
        raise PostProcessingError(f'无法启动 FFmpeg：{exc}') from exc
    started = time.monotonic()
    try:
        while True:
            if check_pause:
                check_pause()
            if timeout is not None and time.monotonic() - started > timeout:
                raise PostProcessingError('FFmpeg 媒体检查超时。')
            try:
                stdout, stderr = process.communicate(timeout=.1)
                if check_pause:
                    check_pause()
                return process.returncode, stdout or '', stderr or ''
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()


def probe_media(path, ffmpeg, check_pause=None):
    """Return actual stream codecs/pixel format from FFmpeg's input inspection."""
    media = Path(path)
    if not media.is_file() or not media.stat().st_size:
        raise PostProcessingError('媒体检查失败：下载文件不存在或为空。')
    code, _, text = _run_process(
        [ffmpeg, '-nostdin', '-hide_banner', '-i', media], check_pause, timeout=30)
    # With an input but no output FFmpeg intentionally returns 1.  Accept only
    # this specific successful inspection, not arbitrary failed decoder output.
    if code != 1 or 'Input #0,' not in text or 'At least one output file must be specified' not in text:
        detail = ' '.join(text.split())[-700:]
        raise PostProcessingError('媒体检查失败：无法读取下载文件。' + (f' {detail}' if detail else ''))
    video = None
    audios = []
    for line in text.splitlines():
        if not re.match(r'\s*Stream #0:\d+', line):
            continue
        if '(attached pic)' not in line and video is None and (match := re.search(r'Video:\s*([\w]+)', line)):
            # The format may include range/colour information in parentheses.
            pixel = re.search(r',\s*((?:yuvj?|yuva|gbr|gray|rgb|bgr|nv|p0|p2)[\w]+)(?:\(|,|\s|$)', line)
            dimensions = re.search(r',\s*(\d+)x(\d+)(?:\s|,|\[)', line)
            video = {'video_codec': match[1].lower(), 'pixel_format': pixel[1].lower() if pixel else '',
                     'color_transfer': _colour_transfer(line),
                     'width': int(dimensions[1]) if dimensions else None,
                     'height': int(dimensions[2]) if dimensions else None}
        if match := re.search(r'Audio:\s*([\w]+)', line):
            audios.append(match[1].lower())
    if video is None:
        raise PostProcessingError('媒体检查失败：文件中没有可用的视频画面。')
    container = re.search(r'^Input #0,\s*(.+?),\s+from\s', text, re.M)
    if not container:
        raise PostProcessingError('媒体检查失败：无法确认下载文件的实际容器。')
    return {**video, 'container': container[1].strip().lower(),
            'audio_codec': audios[0] if audios else None, 'audio_codecs': audios}


def _compatible_video(media):
    return media['video_codec'] == 'h264' and media['pixel_format'] in COMPATIBLE_PIXEL_FORMATS


def _compatible_audio(media):
    return all(codec == 'aac' for codec in media['audio_codecs'])


class EditingCompatibleMP4PP(FFmpegPostProcessor):
    """Keep compatible streams; otherwise encode H.264/AAC before final commit."""
    def __init__(self, downloader=None, hardware_encoding='auto'):
        super().__init__(downloader)
        if hardware_encoding not in ('auto', 'cpu'):
            raise ValueError('硬件编码设置必须为 auto 或 cpu。')
        self.hardware_encoding = hardware_encoding

    def _check_pause(self):
        callback = self.get_param('collector_check_pause')
        if callback:
            callback()

    def _encoder_names(self):
        code, stdout, stderr = _run_process(
            [self.executable, '-nostdin', '-hide_banner', '-encoders'], self._check_pause, timeout=30)
        if code:
            self.report_warning('无法列出显卡编码器，将使用 CPU 编码。')
            return set()
        return set(re.findall(r'^\s*[VAS][A-Z.]{5}\s+(\S+)', stdout + '\n' + stderr, re.M))

    def _encoding_status(self, stage, detail):
        self._check_pause()
        callback = self.get_param('collector_encoding_status')
        if callback:
            callback(stage, detail)

    def _validate_output(self, temporary):
        self._encoding_status('verifying', '正在检查转换结果的音画完整性，请稍候。')
        callback = self.get_param('collector_validate_converted')
        if callback:
            from media_validation import MediaValidationError
            try:
                callback(temporary)
            except MediaValidationError as exc:
                raise PostProcessingError(str(exc)) from exc
            self._check_pause()
            return
        command = [self.executable, '-nostdin', '-hide_banner', '-v', 'error',
                   '-xerror', '-err_detect', 'explode', '-i', temporary,
                   '-map', '0:V', '-map', '0:a?', '-f', 'null', '-']
        code, _, stderr = _run_process(command, self._check_pause)
        if code:
            detail = ' '.join(stderr.split())[-900:]
            raise PostProcessingError('校验失败：转换后的视频或音频无法完整解码。'
                                      + (f' FFmpeg：{detail}' if detail else ''))

    def _encode(self, source, temporary, video_encoder, audio_encoder):
        command = [self.executable, '-nostdin', '-hide_banner', '-loglevel', 'warning',
                   '-nostats', '-y', '-xerror', '-err_detect', 'explode', '-i', source,
                   '-map', '0:V:0', '-map', '0:a?', '-map_metadata', '0', '-map_chapters', '0',
                   '-c:v', video_encoder]
        if video_encoder != 'copy':
            command.extend(['-pix_fmt', 'yuv420p'])
            if getattr(self, '_pad_odd_dimensions', False):
                command.extend(['-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2'])
            if video_encoder == 'h264_nvenc':
                command.extend(['-preset', 'p5', '-rc', 'vbr', '-cq', '19', '-b:v', '0'])
            elif video_encoder == 'h264_qsv':
                command.extend(['-preset', 'medium', '-global_quality', '19', '-look_ahead', '0'])
            elif video_encoder == 'h264_amf':
                command.extend(['-quality', 'quality', '-rc', 'cqp', '-qp_i', '19', '-qp_p', '21', '-qp_b', '23'])
            else:
                command.extend(['-preset', 'medium', '-crf', '18'])
        command.extend(['-c:a', audio_encoder])
        if audio_encoder == 'aac':
            command.extend(['-b:a', '192k'])
        command.extend(['-movflags', '+faststart', '-f', 'mp4', temporary])
        code, _, stderr = _run_process(command, self._check_pause)
        if code:
            detail = ' '.join(stderr.split())[-900:]
            raise PostProcessingError(f'{video_encoder} 转换失败。' + (f' FFmpeg：{detail}' if detail else ''))

    @staticmethod
    def _record(info, media, video_encoder, audio_encoder):
        info.update(output_profile='editing', output_video_encoder=video_encoder,
                    output_audio_encoder=audio_encoder if media['audio_codecs'] else None,
                    output_video_codec=media['video_codec'], output_audio_codec=media['audio_codec'] or 'none',
                    output_pix_fmt=media['pixel_format'],
                    output_color_transfer=media.get('color_transfer'),
                    output_width=media['width'], output_height=media['height'],
                    output_hardware_encoding=video_encoder in HARDWARE_ENCODERS,
                    vcodec=media['video_codec'], acodec=media['audio_codec'] or 'none')

    def run(self, info, *, destination=None):
        self._check_pause()
        self.check_version()
        source = Path(info['filepath'])
        media = probe_media(source, self.executable, self._check_pause)
        copy_video, copy_audio = _compatible_video(media), _compatible_audio(media)
        if not copy_video and media.get('color_transfer') in HDR_TRANSFERS:
            raise PostProcessingError('HDR 视频需要单独的色调映射，剪辑兼容模式暂不自动转码；'
                                      '请选择“保留原编码”。原下载文件已保留。')
        if (destination is None and source.suffix.lower() == '.mp4' and 'mp4' in media['container'].split(',')
                and copy_video and copy_audio):
            self.to_screen('已为剪辑兼容的 H.264 / AAC MP4，保留原编码，无需转码。')
            self._record(info, media, 'copy', 'copy')
            info.update(ext='mp4', format='mp4')
            return [], info
        target = Path(destination) if destination is not None else source.with_suffix('.mp4')
        if destination is None and source.suffix.lower() == '.mp4':
            target = source
        if destination is not None and target.resolve() == source.resolve():
            raise PostProcessingError('输出文件必须与原视频分开。')
        if target != source and target.exists():
            raise PostProcessingError('剪辑兼容转换未执行：目标 MP4 已存在，原下载文件已保留。')
        audio_encoder = 'copy' if copy_audio else 'aac'
        self._pad_odd_dimensions = bool(not copy_video and any(
            dimension is not None and dimension % 2 for dimension in (media['width'], media['height'])))
        expected_dimensions = tuple(dimension + dimension % 2 if self._pad_odd_dimensions and dimension is not None else dimension
                                    for dimension in (media['width'], media['height']))
        if self._pad_odd_dimensions:
            self.to_screen('源画面尺寸为奇数，将在边缘补齐至偶数尺寸以兼容 H.264 4:2:0。')
        if copy_video:
            encoders = ['copy']
            self.to_screen('保留 H.264 视频码流，仅处理封装或音频编码。')
        else:
            listed = self._encoder_names() if self.hardware_encoding == 'auto' else set()
            encoders = [name for name in HARDWARE_ENCODERS if name in listed] + ['libx264']
        handle, name = tempfile.mkstemp(prefix='.vc-edit-', suffix='.mp4', dir=target.parent)
        os.close(handle)
        temporary = Path(name)
        selected = None
        final_media = None
        try:
            for encoder in encoders:
                self._check_pause()
                if encoder in HARDWARE_ENCODERS:
                    self.to_screen(f'正在尝试显卡 H.264 编码：{encoder}。')
                    self._encoding_status('processing', f'正在使用显卡编码器 {encoder} 转换 H.264 / AAC MP4。')
                elif encoder == 'libx264':
                    self.to_screen('正在使用 CPU（libx264）转换为 H.264 / AAC MP4。')
                    self._encoding_status('processing', '正在使用 CPU（libx264）转换 H.264 / AAC MP4。')
                else:
                    self._encoding_status('processing', '正在保留 H.264 视频码流并处理封装或 AAC 音频。')
                try:
                    self._encode(source, temporary, encoder, audio_encoder)
                    final_media = probe_media(temporary, self.executable, self._check_pause)
                    if not _compatible_video(final_media) or not _compatible_audio(final_media):
                        raise PostProcessingError('转换结果未通过 H.264 / AAC 编码检查。')
                    if expected_dimensions != (final_media['width'], final_media['height']):
                        raise PostProcessingError('转换结果尺寸与下载原视频不一致。')
                    if len(media['audio_codecs']) != len(final_media['audio_codecs']):
                        raise PostProcessingError('转换结果的音频轨道未正确保留。')
                    self._validate_output(temporary)
                    selected = encoder
                    break
                except PostProcessingError as exc:
                    self._check_pause()
                    if encoder not in HARDWARE_ENCODERS:
                        raise
                    self.report_warning(f'显卡编码 {encoder} 未成功，将自动回退其他编码器。{str(exc)[-450:]}')
            self._check_pause()
            if selected is None:
                raise PostProcessingError('未找到可用的 H.264 编码器。')
            if target == source:
                os.replace(temporary, target)
            elif os.name == 'nt':
                # Windows rename fails if a different target appeared meanwhile.
                os.rename(temporary, target)
            else:
                os.link(temporary, target)
                temporary.unlink()
            validated = self.get_param('collector_validated_outputs')
            if isinstance(validated, set):
                validated.add(str(target.resolve()))
            self._record(info, final_media, selected, audio_encoder)
            info.update(filepath=str(target), ext='mp4', format='mp4')
            self.to_screen('剪辑兼容处理完成：' + ('显卡编码 ' + selected if selected in HARDWARE_ENCODERS else
                           'CPU 编码' if selected == 'libx264' else '保留视频原码流'))
            return ([str(source)] if destination is None and target != source else []), info
        except PostProcessingError as exc:
            raise PostProcessingError(f'{exc} 原下载文件已保留。') from exc
        except OSError as exc:
            raise PostProcessingError(f'剪辑兼容文件无法保存：{exc}。原下载文件已保留。') from exc
        finally:
            temporary.unlink(missing_ok=True)
