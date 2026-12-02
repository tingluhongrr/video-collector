"""Redact common network credentials before displaying or persisting logs."""
from __future__ import annotations

import re


_USERINFO = re.compile(r'(?i)\b((?:https?|socks(?:4a?|5h?)?)://)[^\s/<>\x22\x27]+@')
_HEADER = re.compile(r'(?im)(\b(?:proxy-authorization|authorization|set-cookie|cookie)\s*:\s*)[^\r\n]+')
_CREDENTIAL_ASSIGNMENT = re.compile(r'(?im)(\b(?:set-cookie|cookie|proxy-authorization|authorization)\s*=\s*)[^\r\n]+')
_QUOTED_FIELD = re.compile(
    r'''(?ix)([\x22\x27](?:proxy-authorization|authorization|set-cookie|cookie|password|access_token|refresh_token)[\x22\x27]\s*:\s*)([\x22\x27])[^\r\n]*?\2''')
_ASSIGNMENT = re.compile(
    r'''(?ix)(\b(?:cookie|password|access_token|refresh_token|authorization)\s*=\s*)(?:[\x22][^\x22\r\n]*[\x22]|[\x27][^\x27\r\n]*[\x27]|[^\s\r\n]+)''')
_QUERY_SECRET = re.compile(
    r'(?i)([?&](?:access_token|refresh_token|token|auth|authorization|signature|sig|key|api_key|x-amz-signature|mstoken|x-bogus|a_bogus)=)[^&#\s\x22\x27]+')


def redact_sensitive(value):
    text = str(value)
    text = _USERINFO.sub(r'\1[已隐藏]@', text)
    text = _QUOTED_FIELD.sub(lambda match: match[1] + match[2] + '[已隐藏]' + match[2], text)
    text = _HEADER.sub(r'\1[已隐藏]', text)
    text = _CREDENTIAL_ASSIGNMENT.sub(r'\1[已隐藏]', text)
    text = _ASSIGNMENT.sub(r'\1[已隐藏]', text)
    return _QUERY_SECRET.sub(r'\1[已隐藏]', text)
