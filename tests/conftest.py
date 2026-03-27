from __future__ import annotations

import hashlib
import hmac
import socket
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

import boto3
import pytest
import uvicorn
from botocore.config import Config as BotoConfig

from stubby_s3.app import create_app
from stubby_s3.config import Config
from stubby_s3.db import Database


@pytest.fixture
def credentials() -> tuple[str, str]:
    return ("STUBTESTACCESSKEY1", "stubby-test-secret-key-1234567890")


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(
        data_dir=tmp_path / "data",
        bind_host="127.0.0.1",
        bind_port=0,
        region="us-east-1",
        max_clock_skew_seconds=300,
    )


@pytest.fixture
def db(config: Config, credentials: tuple[str, str]) -> Database:
    database = Database(config.db_path)
    config.ensure_dirs()
    database.init()
    access_key, secret_key = credentials
    database.create_access_key(access_key, secret_key)
    return database


@pytest.fixture
def app(config: Config, db: Database):
    return create_app(config)


def send_signed_request(
    endpoint_url: str,
    credentials: tuple[str, str],
    method: str,
    path: str,
    *,
    params: dict[str, str] | list[tuple[str, str]] | None = None,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
    timestamp: datetime | None = None,
    payload_hash: str | None = None,
) -> object:
    import httpx

    url = _build_url(endpoint_url, path, params)
    signed_headers = sign_v4_request(
        method=method,
        url=url,
        access_key=credentials[0],
        secret_key=credentials[1],
        body=body,
        region="us-east-1",
        headers=headers,
        timestamp=timestamp,
        payload_hash=payload_hash,
    )
    with httpx.Client(base_url=endpoint_url) as client:
        return client.request(method, path, params=params, content=body, headers=signed_headers)


@pytest.fixture
def live_server(config: Config, db: Database):
    with running_server(create_app(config)) as url:
        yield url


@contextmanager
def running_server(app):
    port = _get_free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    url = f"http://127.0.0.1:{port}"
    while time.time() < deadline:
        if server.started:
            break
        time.sleep(0.05)
    else:
        server.should_exit = True
        thread.join(timeout=5)
        raise RuntimeError("uvicorn server did not start")
    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.fixture
def boto3_client(live_server: str, credentials: tuple[str, str]):
    return boto3.client(
        "s3",
        region_name="us-east-1",
        endpoint_url=live_server,
        aws_access_key_id=credentials[0],
        aws_secret_access_key=credentials[1],
        config=BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def sign_v4_request(
    *,
    method: str,
    url: str,
    access_key: str,
    secret_key: str,
    body: bytes,
    region: str,
    headers: dict[str, str] | None = None,
    timestamp: datetime | None = None,
    payload_hash: str | None = None,
) -> dict[str, str]:
    timestamp = timestamp or datetime.now(UTC)
    amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
    scope_date = timestamp.strftime("%Y%m%d")
    payload_hash = payload_hash or hashlib.sha256(body).hexdigest()

    parsed = urlsplit(url)
    header_map = {key.lower(): value.strip() for key, value in (headers or {}).items()}
    header_map["host"] = parsed.netloc
    header_map["x-amz-content-sha256"] = payload_hash
    header_map["x-amz-date"] = amz_date

    signed_headers = sorted(header_map)
    canonical_headers = "".join(f"{name}:{' '.join(header_map[name].split())}\n" for name in signed_headers)
    canonical_request = "\n".join(
        [
            method.upper(),
            _canonical_uri(parsed.path),
            _canonical_query_string(parsed.query),
            canonical_headers,
            ";".join(signed_headers),
            payload_hash,
        ]
    )
    credential_scope = f"{scope_date}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    signing_key = _signing_key(secret_key, scope_date, region, "s3")
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    result = dict(header_map)
    result["Authorization"] = (
        "AWS4-HMAC-SHA256 "
        f"Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={';'.join(signed_headers)}, "
        f"Signature={signature}"
    )
    return result


def _build_url(base_url: str, path: str, params: dict[str, str] | list[tuple[str, str]] | None) -> str:
    if params:
        return f"{base_url.rstrip('/')}{path}?{urlencode(params, doseq=True)}"
    return f"{base_url.rstrip('/')}{path}"


def _canonical_uri(path: str) -> str:
    pieces = [quote(unquote(piece), safe="-_.~") for piece in path.split("/")]
    canonical = "/".join(pieces)
    return canonical if canonical.startswith("/") else "/" + canonical


def _canonical_query_string(query: str) -> str:
    if not query:
        return ""
    pairs: list[tuple[str, str]] = []
    for part in query.split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
        else:
            key, value = part, ""
        pairs.append((quote(unquote(key), safe="-_.~"), quote(unquote(value), safe="-_.~")))
    pairs.sort()
    return "&".join(f"{key}={value}" for key, value in pairs)


def _signing_key(secret_key: str, scope_date: str, region: str, service: str) -> bytes:
    key = ("AWS4" + secret_key).encode("utf-8")
    for piece in (scope_date, region, service, "aws4_request"):
        key = hmac.new(key, piece.encode("utf-8"), hashlib.sha256).digest()
    return key


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
