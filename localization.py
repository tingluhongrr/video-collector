"""Translate application-owned strings only. Site data, paths and stored IDs stay intact."""
from pathlib import Path

from translations import ENGLISH_SINGULAR, MESSAGES

LANGUAGES = {'zh-CN': '简体中文', 'zh-TW': '繁體中文', 'en': 'English'}
PREFERENCES = ('default', 'system', *LANGUAGES)
_active = 'zh-CN'
_translator = None


def language():
    return _active


def resolve_language(preference, root, system):
    if isinstance(preference, str) and preference in LANGUAGES:
        return preference
    if preference != 'system':
        try:
            marker = Path(root) / 'ui-language.txt'
            installed = marker.read_text(encoding='ascii').strip() if marker.stat().st_size < 32 else ''
            if installed in LANGUAGES:
                return installed
        except (OSError, ValueError):
            pass
    parts = system.lower().replace('_', '-').split('-')
    if parts[0] == 'zh':
        return 'zh-TW' if set(parts) & {'tw', 'hk', 'mo', 'hant'} else 'zh-CN'
    return 'en'


def activate(locale):
    global _active, _translator
    from PySide6.QtCore import QCoreApplication, QLibraryInfo, QTranslator
    if locale not in LANGUAGES:
        raise ValueError('Unknown interface language')
    _active = locale
    app = QCoreApplication.instance()
    if app:
        if _translator is not None:
            app.removeTranslator(_translator)
            _translator = None
        if locale.startswith('zh'):
            candidate = QTranslator()
            folder = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
            if candidate.load('qtbase_' + locale.replace('-', '_'), folder):
                _translator = candidate
                app.installTranslator(candidate)


def tr(source):
    if _active == 'zh-CN':
        return source
    translations = MESSAGES.get(source)
    return translations[0 if _active == 'en' else 1] if translations else source


def format_count(source, *values):
    if _active == 'en' and source in ENGLISH_SINGULAR:
        index, singular = ENGLISH_SINGULAR[source]
        if values[index] == 1:
            return singular.format(*values)
    return tr(source).format(*values)
