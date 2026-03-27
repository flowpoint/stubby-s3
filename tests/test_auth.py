from __future__ import annotations
from datetime import UTC, datetime, timedelta

import httpx

from stubby_s3.app import create_app
from stubby_s3.config import Config
from stubby_s3.db import Database

from .conftest import running_server, send_signed_request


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


def test_optional_auth_allows_anonymous_requests_but_rejects_bad_signatures(tmp_path, credentials):
    config = Config(
        data_dir=tmp_path / "optional-data",
        bind_host="127.0.0.1",
        bind_port=0,
        region="us-east-1",
        max_clock_skew_seconds=300,
        auth_mode="optional",
    )
    db = Database(config.db_path)
    config.ensure_dirs()
    db.init()
    db.create_access_key(*credentials)

    with running_server(create_app(config)) as live_server:
        create_bucket = httpx.put(f"{live_server}/anon-bucket")
        assert create_bucket.status_code == 200

        put_object = httpx.put(
            f"{live_server}/anon-bucket/hello.txt",
            content=b"hello",
            headers={"content-type": "text/plain"},
        )
        assert put_object.status_code == 200

        get_object = httpx.get(f"{live_server}/anon-bucket/hello.txt")
        assert get_object.status_code == 200
        assert get_object.content == b"hello"

        bad_secret = send_signed_request(live_server, (credentials[0], "wrong-secret"), "PUT", "/bad-signed-bucket")
        assert bad_secret.status_code == 403
        assert b"SignatureDoesNotMatch" in bad_secret.content


def test_disabled_auth_ignores_bad_authorization_headers(tmp_path):
    config = Config(
        data_dir=tmp_path / "disabled-data",
        bind_host="127.0.0.1",
        bind_port=0,
        region="us-east-1",
        max_clock_skew_seconds=300,
        auth_mode="disabled",
    )
    db = Database(config.db_path)
    config.ensure_dirs()
    db.init()

    with running_server(create_app(config)) as live_server:
        create_bucket = httpx.put(
            f"{live_server}/disabled-bucket",
            headers={
                "authorization": "AWS4-HMAC-SHA256 garbage",
                "x-amz-date": "not-a-date",
                "x-amz-content-sha256": "not-a-digest",
            },
        )
        assert create_bucket.status_code == 200

        put_object = httpx.put(
            f"{live_server}/disabled-bucket/blob.bin",
            content=b"blob",
            headers={
                "authorization": "totally invalid",
                "x-amz-content-sha256": "wrong",
            },
        )
        assert put_object.status_code == 200
