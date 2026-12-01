"""Authenticated loopback Streamable HTTP MCP server startup."""

import hmac
import ipaddress
import json
import os
from dataclasses import dataclass

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.types import ASGIApp, Receive, Scope, Send

from aaarchive.errors import InputValidationError
from aaarchive.mcp.auth import OAuthJWTConfig
from aaarchive.mcp.projects import ProjectRegistry
from aaarchive.mcp.tools import MCPToolset

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8765
_MCP_PATH = "/mcp"
_LOCAL_ALLOWED_HOSTS = (
    "127.0.0.1",
    "127.0.0.1:*",
    "localhost",
    "localhost:*",
    "[::1]",
    "[::1]:*",
)


@dataclass(frozen=True)
class MCPSettings:
    host: str
    port: int
    token: str | None
    registry: ProjectRegistry
    allowed_hosts: tuple[str, ...]
    oauth: OAuthJWTConfig | None

    @classmethod
    def from_environment(
        cls,
        *,
        host: str | None = None,
        port: int | None = None,
        environ: dict[str, str] | None = None,
    ) -> MCPSettings:
        variables = os.environ if environ is None else environ
        selected_host = host or variables.get("AAARCHIVE_MCP_HOST", _DEFAULT_HOST)
        _validate_loopback_host(selected_host)
        selected_port = (
            _parse_port(str(port))
            if port is not None
            else _parse_port(variables.get("AAARCHIVE_MCP_PORT"))
        )
        oauth_names = (
            "AAARCHIVE_MCP_OAUTH_ISSUER_URL",
            "AAARCHIVE_MCP_OAUTH_RESOURCE_URL",
            "AAARCHIVE_MCP_OAUTH_JWKS_URL",
            "AAARCHIVE_MCP_OAUTH_AUDIENCE",
        )
        oauth_values = tuple(variables.get(name, "").strip() for name in oauth_names)
        has_oauth = any(oauth_values)
        if has_oauth and not all(oauth_values):
            raise InputValidationError(
                "all AAARCHIVE_MCP_OAUTH_* URL and audience settings are required"
            )
        oauth = None
        if has_oauth:
            scope_value = variables.get("AAARCHIVE_MCP_OAUTH_REQUIRED_SCOPES", "aaarchive")
            scopes = tuple(scope for scope in scope_value.split() if scope)
            if not scopes:
                raise InputValidationError("AAARCHIVE_MCP_OAUTH_REQUIRED_SCOPES must not be empty")
            issuer_url, resource_url, jwks_url, audience = oauth_values
            oauth = OAuthJWTConfig(issuer_url, resource_url, jwks_url, audience, scopes)
            token = None
        else:
            token = variables.get("AAARCHIVE_MCP_TOKEN", "") or None
            if token is None:
                raise InputValidationError(
                    "configure OAuth JWT settings or set AAARCHIVE_MCP_TOKEN for local access"
                )
        roots = ProjectRegistry.from_environment(variables.get("AAARCHIVE_WORKSPACE_ROOTS"))
        configured_hosts = variables.get("AAARCHIVE_MCP_ALLOWED_HOSTS", "")
        allowed_hosts = tuple(host.strip() for host in configured_hosts.split(";") if host.strip())
        return cls(
            selected_host,
            selected_port,
            token,
            roots,
            allowed_hosts or _LOCAL_ALLOWED_HOSTS,
            oauth,
        )


class BearerAuthASGI:
    """Enforce the configured bearer token before passing requests to MCP."""

    def __init__(self, inner: ASGIApp, token: str | None) -> None:
        self.inner = inner
        self.expected = None if token is None else f"Bearer {token}".encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.inner(scope, receive, send)
            return
        path = scope.get("path", "")
        method = scope.get("method", "")
        if path == "/health" and method == "GET":
            await _send_json(send, 200, {"status": "ok", "service": "AAArchive MCP"})
            return
        if path not in {_MCP_PATH, "/.well-known/oauth-protected-resource/mcp"}:
            await _send_json(send, 404, {"status": "not_found"})
            return
        if self.expected is not None:
            headers = dict(scope.get("headers", ()))
            supplied = headers.get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                await _send_json(send, 401, {"error": "unauthorized"})
                return
        await self.inner(scope, receive, send)


def build_http_app(
    server: MCPServer,
    *,
    token: str | None,
    allowed_hosts: tuple[str, ...] = _LOCAL_ALLOWED_HOSTS,
) -> BearerAuthASGI:
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(allowed_hosts),
    )
    app = server.streamable_http_app(transport_security=security)
    return BearerAuthASGI(app, token)


def serve(*, host: str | None = None, port: int | None = None) -> None:
    settings = MCPSettings.from_environment(host=host, port=port)
    server = MCPToolset(settings.registry, oauth=settings.oauth).build_server()
    app = build_http_app(server, token=settings.token, allowed_hosts=settings.allowed_hosts)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning", access_log=False)


def _parse_port(value: str | None) -> int:
    if value is None:
        return _DEFAULT_PORT
    try:
        port = int(value)
    except ValueError as error:
        raise InputValidationError("AAARCHIVE_MCP_PORT must be an integer") from error
    if port < 1 or port > 65_535:
        raise InputValidationError("AAARCHIVE_MCP_PORT must be in range 1-65535")
    return port


def _validate_loopback_host(host: str) -> None:
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = host.lower() == "localhost"
    if not is_loopback:
        raise InputValidationError("AAArchive MCP host must be a loopback address")


async def _send_json(send: Send, status: int, value: dict[str, str]) -> None:
    body = json.dumps(value, separators=(",", ":")).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
