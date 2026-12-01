import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from aaarchive.mcp.auth import JWTAccessTokenVerifier, OAuthJWTConfig


def test_external_jwt_verifier_checks_issuer_audience_and_scope() -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update({"kid": "fixture-key", "alg": "RS256", "use": "sig"})
    document = json.dumps({"keys": [public_jwk]}).encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(document)))
            self.end_headers()
            self.wfile.write(document)

        def log_message(self, _format: str, *_args: Any) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        config = OAuthJWTConfig(
            "https://issuer.example.test/",
            "https://mcp.example.test/mcp",
            f"http://127.0.0.1:{httpd.server_port}/jwks",
            "aaarchive-resource",
            ("aaarchive",),
        )
        verifier = JWTAccessTokenVerifier(config)
        now = int(time.time())
        token = jwt.encode(
            {
                "iss": config.issuer_url,
                "aud": config.audience,
                "sub": "fixture-user",
                "client_id": "chatgpt-client",
                "scope": "aaarchive profile",
                "iat": now,
                "exp": now + 60,
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "fixture-key"},
        )
        accepted = asyncio.run(verifier.verify_token(token))
        wrong_audience = jwt.encode(
            {
                "iss": config.issuer_url,
                "aud": "some-other-resource",
                "sub": "fixture-user",
                "scope": "aaarchive",
                "exp": now + 60,
            },
            private_key,
            algorithm="RS256",
            headers={"kid": "fixture-key"},
        )
        rejected = asyncio.run(verifier.verify_token(wrong_audience))
    finally:
        httpd.shutdown()
        thread.join(timeout=3)
        httpd.server_close()

    assert accepted is not None
    assert accepted.client_id == "chatgpt-client"
    assert accepted.subject == "fixture-user"
    assert accepted.scopes == ["aaarchive", "profile"]
    assert accepted.resource == config.resource_server_url
    assert rejected is None
