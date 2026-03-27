from __future__ import annotations
from datetime import UTC, datetime, timedelta

import httpx

from .conftest import send_signed_request


def test_sigv4_success_and_failure_modes(live_server, credentials):
    ok = send_signed_request(live_server, credentials, "PUT", "/auth-bucket")
    assert ok.status_code == 200

    missing = httpx.put(f"{live_server}/missing-auth-bucket")
    assert missing.status_code == 403
    assert b"AccessDenied" in missing.content

    bad_secret = send_signed_request(live_server, (credentials[0], "wrong-secret"), "PUT", "/bad-secret-bucket")
    assert bad_secret.status_code == 403
    assert b"SignatureDoesNotMatch" in bad_secret.content

    unknown_key = send_signed_request(live_server, ("UNKNOWNACCESSKEY123", credentials[1]), "PUT", "/unknown-key-bucket")
    assert unknown_key.status_code == 403
    assert b"InvalidAccessKeyId" in unknown_key.content

    skewed = send_signed_request(
        live_server,
        credentials,
        "PUT",
        "/skewed-bucket",
        timestamp=datetime.now(UTC) - timedelta(hours=1),
    )
    assert skewed.status_code == 403
    assert b"RequestTimeTooSkewed" in skewed.content
