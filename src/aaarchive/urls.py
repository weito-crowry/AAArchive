"""取得対象URLの最小限の検証とfragment除去。"""

from urllib.parse import urlsplit, urlunsplit

from aaarchive.errors import InputValidationError


def normalize_http_url(value: str) -> str:
    """HTTP(S) URLを検証し、意味を変えずfragmentだけを除く。"""
    candidate = value.strip()
    try:
        parts = urlsplit(candidate)
        _ = parts.port
    except ValueError as error:
        raise InputValidationError("URL is malformed") from error
    if any(character.isspace() for character in parts.netloc):
        raise InputValidationError("URL authority must not contain whitespace")
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise InputValidationError("URL must use http or https and include a host")
    if parts.username is not None or parts.password is not None:
        raise InputValidationError("URL user information is not supported")
    return urlunsplit(parts._replace(fragment=""))
