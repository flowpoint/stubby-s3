from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Iterable
from urllib.parse import quote, unquote

from fastapi import Request

from .config import Config
from .db import AccessKeyRecord, Database
from .errors import S3Error

EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


@dataclass(slots=True)
class VerifiedSigV4:
    access_key: AccessKeyRecord
    payload_hash: str
    signed_headers: list[str]
    request_time: datetime


@dataclass(slots=True)
class ParsedAuthorization:
    access_key_id: str
    scope_date: str
    region: str
    service: str
    signed_headers: list[str]
    signature: str

    @property
    def credential_scope(self) -> str:
        return f"{self.scope_date}/{self.region}/{self.service}/aws4_request"


def verify_sigv4(request: Request, db: Database, config: Config) -> VerifiedSigV4:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        raise S3Error(
            "AccessDenied",
            "AWS SigV4 Authorization header required",
            status_code=403,
            resource=request.url.path,
        )
    parsed = parse_authorization_header(auth_header, config)
    key_record = db.get_access_key(parsed.access_key_id)
    if key_record is None or not key_record.enabled:
        raise S3Error(
            "InvalidAccessKeyId",
            "The AWS Access Key Id you provided does not exist in our records.",
            status_code=403,
            resource=request.url.path,
        )

    amz_date = request.headers.get("x-amz-date")
    if not amz_date:
        raise S3Error(
            "AccessDenied",
            "Missing x-amz-date header",
            status_code=403,
            resource=request.url.path,
        )
    request_time = parse_amz_date(amz_date)
    if request_time.strftime("%Y%m%d") != parsed.scope_date:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "Credential scope date does not match x-amz-date.",
            status_code=400,
            resource=request.url.path,
        )
    skew_seconds = abs((datetime.now(UTC) - request_time).total_seconds())
    if skew_seconds > config.max_clock_skew_seconds:
        raise S3Error(
            "RequestTimeTooSkewed",
            "The difference between the request time and the server's time is too large.",
            status_code=403,
            resource=request.url.path,
        )

    payload_hash = request.headers.get("x-amz-content-sha256")
    if not payload_hash:
        raise S3Error(
            "AccessDenied",
            "Missing x-amz-content-sha256 header",
            status_code=403,
            resource=request.url.path,
        )
    if payload_hash != "UNSIGNED-PAYLOAD" and not _is_hex_digest(payload_hash):
        raise S3Error(
            "InvalidDigest",
            "x-amz-content-sha256 must be a SHA256 digest or UNSIGNED-PAYLOAD.",
            status_code=400,
            resource=request.url.path,
        )

    canonical_request = build_canonical_request(
        request=request,
        signed_headers=parsed.signed_headers,
        payload_hash=payload_hash,
    )
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            parsed.credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    expected_signature = sign_string_to_sign(
        secret_key=key_record.secret_key,
        scope_date=parsed.scope_date,
        region=parsed.region,
        service=parsed.service,
        string_to_sign=string_to_sign,
    )
    if not hmac.compare_digest(expected_signature, parsed.signature):
        raise S3Error(
            "SignatureDoesNotMatch",
            "The request signature we calculated does not match the signature you provided.",
            status_code=403,
            resource=request.url.path,
        )
    return VerifiedSigV4(
        access_key=key_record,
        payload_hash=payload_hash,
        signed_headers=parsed.signed_headers,
        request_time=request_time,
    )


def parse_authorization_header(value: str, config: Config) -> ParsedAuthorization:
    algorithm, _, attrs = value.partition(" ")
    if algorithm != "AWS4-HMAC-SHA256" or not attrs:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "Unsupported authorization algorithm.",
            status_code=400,
        )
    parsed: dict[str, str] = {}
    for piece in attrs.split(","):
        key, sep, raw_value = piece.strip().partition("=")
        if not sep or not key or not raw_value:
            raise S3Error(
                "AuthorizationHeaderMalformed",
                "Malformed Authorization header.",
                status_code=400,
            )
        parsed[key] = raw_value
    credential = parsed.get("Credential")
    signature = parsed.get("Signature")
    signed_headers_text = parsed.get("SignedHeaders")
    if not credential or not signature or not signed_headers_text:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "Authorization header missing Credential, SignedHeaders, or Signature.",
            status_code=400,
        )
    credential_parts = credential.split("/")
    if len(credential_parts) != 5 or credential_parts[4] != "aws4_request":
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "Credential scope must be access/date/region/service/aws4_request.",
            status_code=400,
        )
    access_key_id, scope_date, region, service, _ = credential_parts
    if region != config.region:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            f"Region mismatch. Expected {config.region}.",
            status_code=400,
        )
    if service != config.service:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            f"Service mismatch. Expected {config.service}.",
            status_code=400,
        )
    signed_headers = [header.strip().lower() for header in signed_headers_text.split(";") if header.strip()]
    if not signed_headers:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "SignedHeaders must not be empty.",
            status_code=400,
        )
    if signed_headers != sorted(signed_headers):
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "SignedHeaders must be lowercase and sorted.",
            status_code=400,
        )
    if not _is_hex_digest(signature):
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "Signature must be a hex digest.",
            status_code=400,
        )
    return ParsedAuthorization(
        access_key_id=access_key_id,
        scope_date=scope_date,
        region=region,
        service=service,
        signed_headers=signed_headers,
        signature=signature,
    )


def build_canonical_request(
    *,
    request: Request,
    signed_headers: list[str],
    payload_hash: str,
) -> str:
    canonical_headers, signed_headers_text = canonicalize_headers(request, signed_headers)
    return "\n".join(
        [
            request.method.upper(),
            canonicalize_path(request.scope.get("raw_path", b"/")),
            canonicalize_query_string(request.scope.get("query_string", b"")),
            canonical_headers,
            signed_headers_text,
            payload_hash,
        ]
    )


def canonicalize_path(raw_path: bytes) -> str:
    path = raw_path.decode("utf-8") or "/"
    pieces = [quote(unquote(piece), safe="-_.~") for piece in path.split("/")]
    canonical = "/".join(pieces)
    if not canonical.startswith("/"):
        canonical = "/" + canonical
    return canonical or "/"


def canonicalize_query_string(raw_query: bytes) -> str:
    if not raw_query:
        return ""
    pairs: list[tuple[str, str]] = []
    for part in raw_query.decode("utf-8").split("&"):
        if "=" in part:
            raw_key, raw_value = part.split("=", 1)
        else:
            raw_key, raw_value = part, ""
        pairs.append(
            (
                quote(unquote(raw_key), safe="-_.~"),
                quote(unquote(raw_value), safe="-_.~"),
            )
        )
    pairs.sort()
    return "&".join(f"{key}={value}" for key, value in pairs)


def canonicalize_headers(request: Request, signed_headers: list[str]) -> tuple[str, str]:
    raw_headers: dict[str, list[str]] = {}
    for raw_name, raw_value in request.scope["headers"]:
        name = raw_name.decode("latin-1").lower()
        value = " ".join(raw_value.decode("latin-1").strip().split())
        raw_headers.setdefault(name, []).append(value)

    lines: list[str] = []
    for header_name in signed_headers:
        values = raw_headers.get(header_name)
        if not values:
            raise S3Error(
                "AuthorizationHeaderMalformed",
                f"Signed header {header_name!r} is missing from the request.",
                status_code=400,
                resource=request.url.path,
            )
        lines.append(f"{header_name}:{','.join(values)}")
    return "\n".join(lines) + "\n", ";".join(signed_headers)


def sign_string_to_sign(
    *,
    secret_key: str,
    scope_date: str,
    region: str,
    service: str,
    string_to_sign: str,
) -> str:
    key = ("AWS4" + secret_key).encode("utf-8")
    for piece in (scope_date, region, service, "aws4_request"):
        key = hmac.new(key, piece.encode("utf-8"), hashlib.sha256).digest()
    return hmac.new(key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()


def parse_amz_date(value: str) -> datetime:
    try:
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise S3Error(
            "AuthorizationHeaderMalformed",
            "x-amz-date must be in YYYYMMDDTHHMMSSZ format.",
            status_code=400,
        ) from exc


def _is_hex_digest(value: str) -> bool:
    if len(value) not in (64, 64):
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True
