from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from .auth import EMPTY_SHA256
from .db import BucketRecord, Database, MultipartUploadRecord, ObjectRecord
from .errors import S3Error
from .xmlresp import ListPage, strip_etag

BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")


@dataclass(slots=True)
class ByteRange:
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start + 1


@dataclass(slots=True)
class CompletedPart:
    part_number: int
    etag: str


def validate_bucket_name(bucket: str) -> None:
    if not BUCKET_RE.fullmatch(bucket):
        raise S3Error(
            "InvalidBucketName",
            "Bucket names must be 3-63 chars of lowercase letters, digits, dots, or hyphens.",
            status_code=400,
            resource=f"/{bucket}",
        )


def get_bucket_or_404(db: Database, bucket_name: str) -> BucketRecord:
    bucket = db.get_bucket(bucket_name)
    if bucket is None:
        raise S3Error("NoSuchBucket", "The specified bucket does not exist.", status_code=404, resource=f"/{bucket_name}")
    return bucket


def get_object_or_404(db: Database, bucket_id: int, bucket_name: str, key: str) -> ObjectRecord:
    obj = db.get_object(bucket_id, key)
    if obj is None:
        raise S3Error(
            "NoSuchKey",
            "The specified key does not exist.",
            status_code=404,
            resource=f"/{bucket_name}/{key}",
        )
    return obj


def get_upload_or_404(db: Database, upload_id: str, bucket_id: int, bucket_name: str, key: str) -> MultipartUploadRecord:
    upload = db.get_multipart_upload(upload_id)
    if upload is None or upload.bucket_id != bucket_id or upload.key != key:
        raise S3Error(
            "NoSuchUpload",
            "The specified multipart upload does not exist.",
            status_code=404,
            resource=f"/{bucket_name}/{key}",
        )
    return upload


def verify_payload_hash(expected: str, actual_sha256: str, resource: str) -> None:
    if expected in ("UNSIGNED-PAYLOAD", actual_sha256):
        return
    raise S3Error(
        "XAmzContentSHA256Mismatch",
        "The provided x-amz-content-sha256 header does not match the request payload.",
        status_code=400,
        resource=resource,
    )


def verify_empty_payload_hash(expected: str, resource: str) -> None:
    verify_payload_hash(expected, EMPTY_SHA256, resource)


def parse_single_range(header_value: str, size: int) -> ByteRange:
    value = header_value.strip()
    if not value.startswith("bytes="):
        raise invalid_range()
    ranges = value[6:]
    if "," in ranges:
        raise invalid_range()
    start_text, sep, end_text = ranges.partition("-")
    if not sep:
        raise invalid_range()
    if not start_text and not end_text:
        raise invalid_range()
    if start_text:
        try:
            start = int(start_text)
        except ValueError as exc:
            raise invalid_range() from exc
        if start < 0:
            raise invalid_range()
        if end_text:
            try:
                end = int(end_text)
            except ValueError as exc:
                raise invalid_range() from exc
            if end < start:
                raise invalid_range()
        else:
            end = size - 1
    else:
        try:
            suffix_length = int(end_text)
        except ValueError as exc:
            raise invalid_range() from exc
        if suffix_length <= 0:
            raise invalid_range()
        if suffix_length >= size:
            return ByteRange(0, size - 1)
        start = size - suffix_length
        end = size - 1
    if start >= size:
        raise invalid_range()
    end = min(end, size - 1)
    return ByteRange(start, end)


def invalid_range() -> S3Error:
    return S3Error("InvalidRange", "The requested range is not satisfiable.", status_code=416)


def encode_continuation_token(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii")


def decode_continuation_token(token: str) -> str:
    try:
        padded = token + "=" * (-len(token) % 4)
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except Exception as exc:
        raise S3Error("InvalidArgument", "Invalid continuation-token.", status_code=400) from exc


def build_list_page(
    *,
    objects: list[ObjectRecord],
    prefix: str,
    delimiter: str | None,
    max_keys: int,
    after_key: str | None,
    continuation_token: str | None,
    start_after: str | None,
    marker: str | None,
    encoding_type: str | None,
) -> ListPage:
    contents: list[ObjectRecord] = []
    common_prefixes: list[str] = []
    seen_prefixes: set[str] = set()
    count = 0
    truncated = False
    next_token = None
    last_emitted_key = after_key

    if max_keys == 0:
        if objects:
            truncated = True
            next_token = encode_continuation_token(after_key or "")
        return ListPage(
            contents=contents,
            common_prefixes=common_prefixes,
            prefix=prefix,
            delimiter=delimiter,
            max_keys=max_keys,
            key_count=count,
            is_truncated=truncated,
            continuation_token=continuation_token,
            next_continuation_token=next_token,
            start_after=start_after,
            marker=marker,
            next_marker=after_key,
            encoding_type=encoding_type,
        )

    index = 0
    while index < len(objects):
        obj = objects[index]
        if delimiter:
            suffix = obj.key[len(prefix) :]
            if delimiter in suffix:
                common_prefix = prefix + suffix.split(delimiter, 1)[0] + delimiter
                if common_prefix in seen_prefixes:
                    index += 1
                    continue
                seen_prefixes.add(common_prefix)
                if count >= max_keys:
                    truncated = True
                    next_token = encode_continuation_token(last_emitted_key or "")
                    break
                common_prefixes.append(common_prefix)
                count += 1
                while index < len(objects) and objects[index].key.startswith(common_prefix):
                    last_emitted_key = objects[index].key
                    index += 1
                continue

        if count >= max_keys:
            truncated = True
            next_token = encode_continuation_token(last_emitted_key or "")
            break
        contents.append(obj)
        count += 1
        last_emitted_key = obj.key
        index += 1

    return ListPage(
        contents=contents,
        common_prefixes=common_prefixes,
        prefix=prefix,
        delimiter=delimiter,
        max_keys=max_keys,
        key_count=count,
        is_truncated=truncated,
        continuation_token=continuation_token,
        next_continuation_token=next_token,
        start_after=start_after,
        marker=marker,
        next_marker=last_emitted_key if truncated else None,
        encoding_type=encoding_type,
    )


def parse_complete_multipart_upload(body: bytes) -> list[CompletedPart]:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise S3Error("MalformedXML", "The XML you provided was not well-formed.", status_code=400) from exc

    parts: list[CompletedPart] = []
    for part in root.findall(".//{*}Part"):
        number_text = _child_text(part, "PartNumber")
        etag = strip_etag(_child_text(part, "ETag"))
        try:
            number = int(number_text)
        except ValueError as exc:
            raise S3Error("InvalidPart", "PartNumber must be an integer.", status_code=400) from exc
        validate_part_number(number)
        parts.append(CompletedPart(part_number=number, etag=etag))
    if not parts:
        raise S3Error("MalformedXML", "CompleteMultipartUpload requires at least one part.", status_code=400)
    previous = 0
    for part in parts:
        if part.part_number <= previous:
            raise S3Error("InvalidPartOrder", "Parts must be in ascending order.", status_code=400)
        previous = part.part_number
    return parts


def validate_part_number(part_number: int) -> None:
    if not 1 <= part_number <= 10000:
        raise S3Error("InvalidArgument", "partNumber must be between 1 and 10000.", status_code=400)


def validate_encoding_type(value: str | None) -> str | None:
    if value is None:
        return None
    if value != "url":
        raise S3Error("InvalidArgument", "encoding-type must be url when provided.", status_code=400)
    return value


def _child_text(element: ET.Element, local_name: str) -> str:
    child = element.find(f"./{{*}}{local_name}")
    if child is None or child.text is None:
        raise S3Error("MalformedXML", f"Missing {local_name} element.", status_code=400)
    return child.text
