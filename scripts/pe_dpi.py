"""Read the application DPI declarations from the EXE's actual PE resources."""

import xml.etree.ElementTree as ET


_SETTINGS = './{urn:schemas-microsoft-com:asm.v3}application/{urn:schemas-microsoft-com:asm.v3}windowsSettings/'
_OLD_DPI = '{http://schemas.microsoft.com/SMI/2005/WindowsSettings}dpiAware'
_NEW_DPI = '{http://schemas.microsoft.com/SMI/2016/WindowsSettings}dpiAwareness'


def dpi_settings(manifest):
    try:
        root = ET.fromstring(manifest)
    except ET.ParseError:
        return {'error': '无法解析应用程序清单 XML。', 'ok': False}
    legacy = root.findall(_SETTINGS + _OLD_DPI)
    modern = root.findall(_SETTINGS + _NEW_DPI)
    dpi_aware = (legacy[0].text or '').strip() if len(legacy) == 1 else ''
    dpi_awareness = [part.strip() for part in (modern[0].text or '').split(',')] if len(modern) == 1 else []
    return {'dpiAware': dpi_aware, 'dpiAwareness': dpi_awareness,
            'ok': root.tag == '{urn:schemas-microsoft-com:asm.v1}assembly'
            and root.get('manifestVersion') == '1.0'
            and dpi_aware.casefold() == 'true/pm'
            and [part.casefold() for part in dpi_awareness] == ['permonitorv2', 'permonitor']}


def audit_dpi_manifest(executable):
    import pefile

    manifests = []
    resource_index = pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']
    manifest_type = pefile.RESOURCE_TYPE['RT_MANIFEST']
    application_manifest_id = 1
    with pefile.PE(str(executable), fast_load=True) as image:
        image.parse_data_directories(directories=[resource_index])
        resources = getattr(image, 'DIRECTORY_ENTRY_RESOURCE', None)
        for resource in resources.entries if resources else ():
            if resource.id != manifest_type:
                continue
            for manifest in resource.directory.entries:
                if manifest.id != application_manifest_id:
                    continue
                for translation in manifest.directory.entries:
                    data = translation.data.struct
                    result = dpi_settings(image.get_data(data.OffsetToData, data.Size))
                    manifests.append({'language_id': translation.id, **result})
    return {'manifests': manifests, 'ok': bool(manifests) and all(entry['ok'] for entry in manifests)}
