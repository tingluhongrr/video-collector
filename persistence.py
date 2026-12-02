"""Atomic JSON writes for settings, metadata and recovery reports."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path


_commit_lock = threading.Lock()


def atomic_json(path, data):
    """Flush a unique sibling file before replacing the last complete document.

    A failed serialization, flush or replacement leaves the previous document
    intact. Each writer owns its temporary name, so concurrent saves cannot
    replace or remove one another's in-progress file.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         dir=path.parent, prefix='.' + path.name + '.',
                                         suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows replacements can briefly conflict even when each source has
        # a distinct name. Keep the short commit step serial within this app.
        with _commit_lock:
            for attempt, delay in enumerate((0.02, 0.06, 0.12, 0)):
                try:
                    os.replace(temporary, path)
                    break
                except OSError as exc:
                    # Indexers, virus scanners and a concurrent history reader
                    # may briefly hold a Windows file without delete sharing.
                    # Permanent access errors still propagate after 0.2 s.
                    if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == 3:
                        raise
                    time.sleep(delay)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # A scanner may also hold the private temporary file. Preserve
                # the original commit error; the last complete JSON is intact.
                pass
