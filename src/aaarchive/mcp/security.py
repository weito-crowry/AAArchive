"""MCP取得先の公開HTTPアドレス検証。"""

import ipaddress
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

from aaarchive.errors import InputValidationError
from aaarchive.urls import normalize_http_url

AddressResolver = Callable[[str, int], Iterable[str]]
_NON_PUBLIC_SUFFIXES = (".localhost", ".local", ".internal", ".test", ".example", ".invalid")


class PublicURLPolicy:
    """private/link-local宛てと、同じ宛先へのredirectを拒否する。"""

    def __init__(self, resolver: AddressResolver | None = None) -> None:
        self.resolver = resolver or _resolve_addresses

    def validate(self, url: str) -> None:
        if len(url) > 4_096:
            raise InputValidationError("HTTP destination URL is too long")
        normalized = normalize_http_url(url)
        parts = urlsplit(normalized)
        host = parts.hostname
        if host is None:
            raise InputValidationError("URL must include a public host")
        lowered = host.rstrip(".").lower()
        if lowered == "localhost" or lowered.endswith(_NON_PUBLIC_SUFFIXES):
            raise InputValidationError("HTTP destination is not a public address")
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            try:
                addresses = tuple(self.resolver(host, port))
            except OSError as error:
                raise InputValidationError("HTTP destination could not be resolved") from error
        else:
            addresses = (str(literal),)
        if not addresses:
            raise InputValidationError("HTTP destination could not be resolved")
        if any(not _is_global_address(address) for address in addresses):
            raise InputValidationError("HTTP destination is not a public address")


def _resolve_addresses(host: str, port: int) -> tuple[str, ...]:
    try:
        return tuple(
            sorted(
                {
                    str(ipaddress.ip_address(result[4][0]))
                    for result in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                }
            )
        )
    except (OSError, ValueError) as error:
        raise OSError("destination resolution failed") from error


def _is_global_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_global
