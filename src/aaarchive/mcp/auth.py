"""JWT bearer verification against a user-configured OAuth issuer."""

import asyncio
from dataclasses import dataclass
from typing import Any

import jwt
from mcp.server.auth.provider import AccessToken


@dataclass(frozen=True)
class OAuthJWTConfig:
    issuer_url: str
    resource_server_url: str
    jwks_url: str
    audience: str
    required_scopes: tuple[str, ...] = ("aaarchive",)


class JWTAccessTokenVerifier:
    """Validate signed JWT access tokens; token issuance stays with the configured IdP."""

    def __init__(self, config: OAuthJWTConfig) -> None:
        self.config = config
        self._jwks = jwt.PyJWKClient(
            config.jwks_url,
            cache_jwk_set=True,
            lifespan=300,
            timeout=5,
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            signing_key = await asyncio.to_thread(self._jwks.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=[signing_key.algorithm_name],
                issuer=self.config.issuer_url,
                audience=self.config.audience,
                options={"require": ["exp"]},
            )
        except jwt.PyJWTError, OSError, TimeoutError, ValueError:
            return None
        client_id = _first_string(claims, "client_id", "azp", "sub")
        if client_id is None:
            return None
        subject = claims.get("sub")
        if not isinstance(subject, str):
            subject = None
        scopes = _scopes(claims)
        expiration = claims.get("exp")
        return AccessToken(
            token=token,
            client_id=client_id,
            scopes=scopes,
            expires_at=int(expiration) if isinstance(expiration, (int, float)) else None,
            resource=self.config.resource_server_url,
            subject=subject,
            claims=claims,
        )


def _first_string(claims: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = claims.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _scopes(claims: dict[str, Any]) -> list[str]:
    value = claims.get("scope", claims.get("scp", []))
    if isinstance(value, str):
        return value.split()
    if isinstance(value, list):
        return [scope for scope in value if isinstance(scope, str)]
    return []
