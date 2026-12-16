"""Small, portable download profiles. Paths, credentials and temporary URLs are excluded."""
from download_plan import FLOORS


QUALITIES = ('best', *(str(height) for height in FLOORS if height))
SWITCHES = ('save_cover', 'save_metadata', 'create_video_folder')
FIELDS = ('default_quality', 'output_profile', *SWITCHES)


def profile(quality, encoding, cover, metadata=True, folders=False):
    return dict(zip(FIELDS, (quality, encoding, cover, metadata, folders)))


BUILTINS = {
    '日常收藏': profile('1080', 'original', True),
    '剪辑素材': profile('best', 'editing', True),
    '节省空间': profile('720', 'original', False),
}


def valid_name(name):
    return (isinstance(name, str) and name.strip() == name and 1 <= len(name) <= 40
            and name.isprintable() and name not in BUILTINS)


def custom_presets(saved):
    result = {}
    if isinstance(saved, dict):
        for name, item in saved.items():
            if (valid_name(name) and isinstance(item, dict) and item.get('default_quality') in QUALITIES
                    and item.get('output_profile') in ('editing', 'original')
                    and all(type(item.get(k)) is bool for k in SWITCHES)):
                result[name] = {key: item[key] for key in FIELDS}
    return result
