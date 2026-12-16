"""Transactional video queue. Store public page IDs, never runtime credentials or stream URLs."""
from __future__ import annotations

from contextlib import closing
from dataclasses import replace
import json
import math
from pathlib import Path
import re
import sqlite3

from batch_workflow import STATUSES
from collector import normalize_url, validate_host, validate_settings
from download_history import available_files
from download_plan import dimension, positive
from security_logging import redact_sensitive


ACTIVE = {'download_waiting', 'download_active', 'paused'}
FINISHED = {'downloaded', 'skipped_archive', 'duplicate'}
STATES = ACTIVE | FINISHED | {'failed', 'cancelled', 'quality_skipped', 'quality_pending', 'missing_file'}
OPTIONS = ('create_video_folder', 'save_metadata', 'segment_workers', 'hardware_encoding', 'output_profile',
           'filename_template', 'minimum_quality', 'quality_policy', 'force_download', 'force_download_id',
           'interval')
DATABASE_ID = 0x56435131  # VCQ1
QUEUE_ERRORS = (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError, OverflowError)


def _text(value, limit=512):
    if not isinstance(value, str):
        return ''
    value = re.sub(r'(?i)\b(?:https?|socks5h?)://\S+', '[链接]', value)
    return redact_sensitive(value).encode('utf-8', 'replace').decode('utf-8')[:limit]


def _preview(info):
    url = normalize_url(info['url'])
    preview = dict(url=url, platform=validate_host(url), id=_text(str(info.get('id') or ''), 128),
                   title=_text(info.get('title'), 1024) or url, uploader=_text(info.get('uploader')),
                   duration=positive(info.get('duration')) or None, qualities=[], plans={})
    for entry in (info.get('qualities') or [])[:128]:
        if isinstance(entry, dict) and (height := dimension(entry.get('height'))):
            width = dimension(entry.get('width'))
            preview['qualities'].append(dict(height=height, width=width,
                                              label=f'{width} × {height}' if width else f'{height}p'))
    for profile in ('editing', 'original'):
        plans = []
        for fmt in ((info.get('plans') or {}).get(profile) or [])[:128]:
            if isinstance(fmt, dict) and (height := dimension(fmt.get('height'))):
                size = fmt.get('bytes')
                plans.append(dict(height=height, width=dimension(fmt.get('width')), fps=positive(fmt.get('fps')),
                                  bytes=size if type(size) is int and 0 < size < 2**64 else None,
                                  transcode=fmt.get('transcode') if type(fmt.get('transcode')) is bool else None))
        if plans:
            preview['plans'][profile] = plans
    return preview


def _result(result, state, roots):
    saved = {'status': state}
    if state == 'downloaded' and result.get('cover_status') in ('saved', 'exists', 'failed', 'unavailable'):
        saved['cover_status'] = result['cover_status']
    for name in ('error', 'hint'):
        if value := _text(result.get(name)):
            saved[name] = value
    # Only restore local, explicitly confirmed MP4 files in known video roots.
    if state in FINISHED - {'duplicate'}:
        files = []
        for entry in result.get('confirmed_files') or ():
            if not isinstance(entry, str) or not entry:
                continue
            path = Path(entry)
            if (path.is_absolute() and path.suffix.lower() == '.mp4' and '..' not in path.parts
                    and any(path.is_relative_to(root) for root in roots)):
                files.append(str(path))
        if files:
            saved.update(files=files, confirmed_files=files, directory=str(Path(files[0]).parent))
    return saved


def pack(row, request):
    options = {field: getattr(request, field) for field in OPTIONS}
    options.update(quality=row['quality'], output=str(request.output), save_cover=request.save_cover)
    preview = _preview(row['preview'])
    data = dict(request=options, preview=preview, url=normalize_url(row['url']), state=row['state'])
    if row.get('download_result') and row['state'] not in ACTIVE:
        data['result'] = _result(row['download_result'], row['state'],
                                 (request.output, *request.legacy_video_directories))
    progress = row.get('progress') or {}
    data['progress'] = {key: int(positive(progress[key])) for key in ('total', 'downloaded')
                        if key in progress and 0 < positive(progress[key]) < 2**63}
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def unpack(payload, base):
    data = json.loads(payload)
    options = data['request']
    values = {field: options[field] for field in OPTIONS}
    values['save_cover'] = options.get('save_cover', base.save_cover)
    output = Path(options['output'])
    roots = (base.output, *(Path(p) for p in base.legacy_video_directories))
    if (output not in roots or '..' in output.parts or not output.is_absolute()
            or any(type(values[k]) is not bool for k in ('save_metadata', 'save_cover', 'create_video_folder', 'force_download'))
            or type(values['interval']) not in (int, float) or not math.isfinite(values['interval'])
            or not re.fullmatch(r'[A-Za-z0-9_-]{0,64}', values['force_download_id'])
            or values['force_download'] != bool(values['force_download_id'])):
        raise ValueError('Invalid stored download options')
    # The data root and site profiles always come from the active application settings.
    request = replace(base, **values, quality=options['quality'], output=output, download=True)
    validate_settings(request)
    state = data['state']
    if state not in STATES:
        raise ValueError('Invalid stored download state')
    if state in ACTIVE:
        state = 'paused'
    preview = _preview(data['preview'])
    row = dict(url=normalize_url(data['url']), preview=preview, quality=request.quality, target_root=str(output))
    if state == 'paused':
        progress = data.get('progress') or {}
        row['progress'] = {name: int(positive(progress.get(name))) for name in ('total', 'downloaded')
                           if 0 < positive(progress.get(name)) < 2**63}
        row['progress']['stage'] = 'paused'
    else:
        result = _result(data.get('result') or {}, state, roots)
        if state in ('downloaded', 'skipped_archive') and not available_files(result):
            state = 'missing_file'
            result = {'status': state, 'hint': '上次的成品文件无法确认，可重新下载或查看下载历史。'}
        row['download_result'] = result
    row.update(state=state, status='已取消' if state == 'cancelled' else STATUSES[state])
    return row, request


class QueueStore:
    """A revision check keeps a second window from silently replacing the first queue."""
    def __init__(self, path):
        self.path = Path(path)
        self.revision = 0
        self.positions = {}
        self.invalid = 0

    def _open(self):
        if self.path.is_symlink() or self.path.resolve() != self.path.absolute():
            raise ValueError('队列文件位置发生变化。')
        db = sqlite3.connect(self.path, timeout=0.25)
        db.execute('PRAGMA trusted_schema = OFF')
        return db

    def load(self, base):
        if not self.path.exists():
            return []
        jobs = []
        with closing(self._open()) as db:
            db.execute('BEGIN')
            if db.execute('PRAGMA application_id').fetchone()[0] != DATABASE_ID:
                raise ValueError('无法识别下载队列版本。')
            self.revision = db.execute('PRAGMA user_version').fetchone()[0]
            for key, position, payload in db.execute('SELECT task, position, payload FROM tasks ORDER BY position'):
                try:
                    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', key):
                        raise ValueError('Invalid task ID')
                    row, request = unpack(payload, base)
                except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, OSError):
                    self.invalid += 1
                    continue
                self.positions[key] = (position, payload)
                jobs.append((key, row, request))
        return jobs

    def save(self, rows, requests, *, changed=None):
        # Finishing one video doesn't require re-encoding every other video's formats.
        current = {}
        for index, (key, row) in enumerate(rows.items()):
            if changed is not None and key not in changed and key in self.positions:
                payload = self.positions[key][1]
            else:
                payload = pack(row, requests[key])
            current[key] = (index, payload)
        if current == self.positions:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            revision = db.execute('PRAGMA user_version').fetchone()[0]
            kind = db.execute('PRAGMA application_id').fetchone()[0]
            if revision != self.revision or kind not in (0, DATABASE_ID):
                raise ValueError('队列已被其他窗口修改。')
            if kind == 0:
                db.execute('CREATE TABLE tasks(task TEXT PRIMARY KEY, position INTEGER NOT NULL, payload TEXT NOT NULL)')
                db.execute(f'PRAGMA application_id = {DATABASE_ID}')
            db.executemany('DELETE FROM tasks WHERE task = ?', [(key,) for key in self.positions.keys() - current.keys()])
            db.executemany('INSERT OR REPLACE INTO tasks(task, position, payload) VALUES (?, ?, ?)',
                           [(key, *record) for key, record in current.items() if self.positions.get(key) != record])
            db.execute(f'PRAGMA user_version = {revision + 1}')
        self.revision += 1
        self.positions = current
