from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import formatdate
from urllib.parse import quote
from xml.etree import ElementTree as ET

from fastapi.responses import Response

from .db import ObjectRecord

S3_NAMESPACE = "http://s3.amazonaws.com/doc/2006-03-01/"


@dataclass(slots=True)
class ListPage:
    contents: list[ObjectRecord]
    common_prefixes: list[str]
    prefix: str
    delimiter: str | None
    max_keys: int
    key_count: int
    is_truncated: bool
    continuation_token: str | None
    next_continuation_token: str | None
    start_after: str | None
    marker: str | None
    next_marker: str | None
    encoding_type: str | None


def quote_etag(etag: str) -> str:
    return f'"{etag}"'


def strip_etag(value: str | None) -> str:
    if not value:
        return ""
    return value.strip().strip('"')


def s3_timestamp(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def http_timestamp(ts: int) -> str:
    return formatdate(ts, usegmt=True)


def xml_response(root: ET.Element, *, status_code: int = 200, headers: dict[str, str] | None = None) -> Response:
    return Response(
        content=ET.tostring(root, encoding="utf-8", xml_declaration=True),
        media_type="application/xml",
        status_code=status_code,
        headers=headers or {},
    )


def error_response(
    code: str,
    message: str,
    *,
    status_code: int,
    resource: str = "",
    request_id: str = "",
) -> Response:
    root = ET.Element("Error")
    ET.SubElement(root, "Code").text = code
    ET.SubElement(root, "Message").text = message
    if resource:
        ET.SubElement(root, "Resource").text = resource
    if request_id:
        ET.SubElement(root, "RequestId").text = request_id
    return xml_response(root, status_code=status_code)


def _encode_list_value(value: str, encoding_type: str | None) -> str:
    if encoding_type == "url":
        return quote(value, safe="/")
    return value


def list_objects_v2_response(bucket_name: str, page: ListPage) -> Response:
    root = ET.Element("ListBucketResult", xmlns=S3_NAMESPACE)
    ET.SubElement(root, "Name").text = bucket_name
    ET.SubElement(root, "Prefix").text = _encode_list_value(page.prefix, page.encoding_type)
    if page.delimiter is not None:
        ET.SubElement(root, "Delimiter").text = _encode_list_value(page.delimiter, page.encoding_type)
    ET.SubElement(root, "MaxKeys").text = str(page.max_keys)
    ET.SubElement(root, "KeyCount").text = str(page.key_count)
    ET.SubElement(root, "IsTruncated").text = str(page.is_truncated).lower()
    if page.encoding_type:
        ET.SubElement(root, "EncodingType").text = page.encoding_type
    if page.continuation_token:
        ET.SubElement(root, "ContinuationToken").text = _encode_list_value(page.continuation_token, page.encoding_type)
    if page.next_continuation_token:
        ET.SubElement(root, "NextContinuationToken").text = _encode_list_value(page.next_continuation_token, page.encoding_type)
    if page.start_after:
        ET.SubElement(root, "StartAfter").text = _encode_list_value(page.start_after, page.encoding_type)
    for obj in page.contents:
        contents = ET.SubElement(root, "Contents")
        ET.SubElement(contents, "Key").text = _encode_list_value(obj.key, page.encoding_type)
        ET.SubElement(contents, "LastModified").text = s3_timestamp(obj.mtime)
        ET.SubElement(contents, "ETag").text = quote_etag(obj.etag)
        ET.SubElement(contents, "Size").text = str(obj.size)
        ET.SubElement(contents, "StorageClass").text = "STANDARD"
    for prefix in page.common_prefixes:
        common = ET.SubElement(root, "CommonPrefixes")
        ET.SubElement(common, "Prefix").text = _encode_list_value(prefix, page.encoding_type)
    return xml_response(root)


def list_objects_v1_response(bucket_name: str, page: ListPage) -> Response:
    root = ET.Element("ListBucketResult", xmlns=S3_NAMESPACE)
    ET.SubElement(root, "Name").text = bucket_name
    ET.SubElement(root, "Prefix").text = _encode_list_value(page.prefix, page.encoding_type)
    if page.marker is not None:
        ET.SubElement(root, "Marker").text = _encode_list_value(page.marker, page.encoding_type)
    ET.SubElement(root, "MaxKeys").text = str(page.max_keys)
    if page.delimiter is not None:
        ET.SubElement(root, "Delimiter").text = _encode_list_value(page.delimiter, page.encoding_type)
    if page.encoding_type:
        ET.SubElement(root, "EncodingType").text = page.encoding_type
    ET.SubElement(root, "IsTruncated").text = str(page.is_truncated).lower()
    if page.next_marker is not None:
        ET.SubElement(root, "NextMarker").text = _encode_list_value(page.next_marker, page.encoding_type)
    for obj in page.contents:
        contents = ET.SubElement(root, "Contents")
        ET.SubElement(contents, "Key").text = _encode_list_value(obj.key, page.encoding_type)
        ET.SubElement(contents, "LastModified").text = s3_timestamp(obj.mtime)
        ET.SubElement(contents, "ETag").text = quote_etag(obj.etag)
        ET.SubElement(contents, "Size").text = str(obj.size)
        ET.SubElement(contents, "StorageClass").text = "STANDARD"
    for prefix in page.common_prefixes:
        common = ET.SubElement(root, "CommonPrefixes")
        ET.SubElement(common, "Prefix").text = _encode_list_value(prefix, page.encoding_type)
    return xml_response(root)


def initiate_multipart_upload_response(bucket: str, key: str, upload_id: str) -> Response:
    root = ET.Element("InitiateMultipartUploadResult", xmlns=S3_NAMESPACE)
    ET.SubElement(root, "Bucket").text = bucket
    ET.SubElement(root, "Key").text = key
    ET.SubElement(root, "UploadId").text = upload_id
    return xml_response(root)


def complete_multipart_upload_response(bucket: str, key: str, etag: str) -> Response:
    root = ET.Element("CompleteMultipartUploadResult", xmlns=S3_NAMESPACE)
    ET.SubElement(root, "Bucket").text = bucket
    ET.SubElement(root, "Key").text = key
    ET.SubElement(root, "ETag").text = quote_etag(etag)
    return xml_response(root)
