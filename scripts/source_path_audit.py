"""Check project-owned release source for machine-specific absolute paths."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRECTORIES = ('assets', 'build_hooks', 'installer', 'scripts')
SOURCE_SUFFIXES = {'.py', '.bat', '.ps1', '.cmd', '.iss', '.manifest', '.json', '.txt'}
DRIVE_PATH = re.compile(r'(?<![\w%])([a-z]:[\\/](?!/)[\w.~-]+(?:[\\/][\w.~-]+)*)(?!\w)', re.IGNORECASE)
PERSONAL_UNIX_PATH = re.compile(r'(?<![\w:/])/(?:Users|home|root|mnt/[a-z])/[\w.~-]+', re.IGNORECASE)


def personal_path_lines(text):
    for line_number, line in enumerate(text.splitlines(), 1):
        normalized = line.replace('\\\\', '\\')
        if PERSONAL_UNIX_PATH.search(normalized) or any(
            match.casefold() != r'c:\windows' for match in DRIVE_PATH.findall(normalized)
        ):
            yield line_number


def audit_source(root=ROOT):
    root = Path(root)
    files = list(root.iterdir())
    for directory in SOURCE_DIRECTORIES:
        files.extend((root / directory).rglob('*'))
    violations = []
    checked = 0
    for path in sorted(files):
        if (path.suffix.lower() not in SOURCE_SUFFIXES or path.name.startswith('test_')
                or path.name in {'settings.json', 'history-hidden.json'} or not path.is_file()):
            continue
        source = path.read_bytes()
        encoding = 'utf-16' if source.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
        checked += 1
        violations.extend({'file': path.relative_to(root).as_posix(), 'line': line}
                          for line in personal_path_lines(source.decode(encoding)))
    return {'checked_files': checked, 'violations': violations, 'ok': bool(checked) and not violations}
