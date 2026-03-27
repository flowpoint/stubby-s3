from __future__ import annotations

import asyncio
import hashlib
import uuid
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse

from .auth import verify_sigv4
from .config import Config
from .db import Database, now_ts
from .errors import S3Error
from .s3_api import (
    build_list_page,
    decode_continuation_token,
    get_bucket_or_404,
    get_object_or_404,
    get_upload_or_404,
    parse_complete_multipart_upload,
    parse_single_range,
    validate_bucket_name,
    validate_encoding_type,
    validate_part_number,
    verify_empty_payload_hash,
    verify_payload_hash,
)
from .storage import Storage
from .xmlresp import (
    complete_multipart_upload_response,
    error_response,
    http_timestamp,
    initiate_multipart_upload_response,
    list_objects_v1_response,
    list_objects_v2_response,
    quote_etag,
)


@dataclass(slots=True)
class AppState:
    config: Config
    db: Database
    storage: Storage


def _payload_hash(request: Request) -> str | None:
    auth = getattr(request.state, "auth", None)
    if auth is None:
        return None
    return auth.payload_hash


def _verify_payload_hash_if_present(request: Request, actual_sha256: str, resource: str) -> None:
    payload_hash = _payload_hash(request)
    if payload_hash is not None:
        verify_payload_hash(payload_hash, actual_sha256, resource)


def _verify_empty_payload_hash_if_present(request: Request, resource: str) -> None:
    payload_hash = _payload_hash(request)
    if payload_hash is not None:
        verify_empty_payload_hash(payload_hash, resource)


def _parse_max_keys(request: Request, resource: str) -> int:
    max_keys_raw = request.query_params.get("max-keys", "1000")
    try:
        max_keys = int(max_keys_raw)
    except ValueError as exc:
        raise S3Error("InvalidArgument", "max-keys must be an integer.", status_code=400, resource=resource) from exc
    if max_keys < 0:
        raise S3Error("InvalidArgument", "max-keys must be non-negative.", status_code=400, resource=resource)
    return min(max_keys, 1000)


def create_app(config: Config | None = None) -> FastAPI:
    config = config or Config.from_env()
    config.ensure_dirs()
    db = Database(config.db_path)
    db.init()
    storage = Storage(config)
    storage.init()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.stubby = AppState(config=config, db=db, storage=storage)

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex[:16]
        try:
            request.state.auth = None
            if request.url.path != "/_stubby/healthz":
                if config.auth_mode == "required":
                    request.state.auth = verify_sigv4(request, db, config)
                elif config.auth_mode == "optional":
                    if request.headers.get("authorization"):
                        request.state.auth = verify_sigv4(request, db, config)
                elif config.auth_mode == "disabled":
                    request.state.auth = None
                else:
                    raise RuntimeError(f"Unsupported auth mode: {config.auth_mode}")
            response = await call_next(request)
        except S3Error as exc:
            response = error_response(
                exc.code,
                exc.message,
                status_code=exc.status_code,
                resource=exc.resource or request.url.path,
                request_id=request.state.request_id,
            )
        response.headers.setdefault("x-amz-request-id", request.state.request_id)
        return response

    @app.exception_handler(S3Error)
    async def handle_s3_error(request: Request, exc: S3Error) -> Response:
        response = error_response(
            exc.code,
            exc.message,
            status_code=exc.status_code,
            resource=exc.resource or request.url.path,
            request_id=getattr(request.state, "request_id", ""),
        )
        response.headers.setdefault("x-amz-request-id", getattr(request.state, "request_id", ""))
        return response

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> Response:
        response = error_response(
            "InternalError",
            "We encountered an internal error. Please try again.",
            status_code=500,
            resource=request.url.path,
            request_id=getattr(request.state, "request_id", ""),
        )
        response.headers.setdefault("x-amz-request-id", getattr(request.state, "request_id", ""))
        return response

    @app.get("/_stubby/healthz")
    async def healthz() -> Response:
        return Response(content="ok", media_type="text/plain")

    @app.put("/{bucket}")
    async def create_bucket(bucket: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        body = await request.body()
        _verify_payload_hash_if_present(request, hashlib.sha256(body).hexdigest(), f"/{bucket}")
        created = db.create_bucket(bucket)
        if created is None:
            raise S3Error(
                "BucketAlreadyOwnedByYou",
                "Your previous request to create the named bucket succeeded and you already own it.",
                status_code=409,
                resource=f"/{bucket}",
            )
        return Response(status_code=200, headers={"Location": f"/{bucket}"})

    @app.delete("/{bucket}")
    async def delete_bucket(bucket: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        _verify_empty_payload_hash_if_present(request, f"/{bucket}")
        outcome = db.delete_bucket(bucket)
        if outcome == "missing":
            raise S3Error("NoSuchBucket", "The specified bucket does not exist.", status_code=404, resource=f"/{bucket}")
        if outcome == "not_empty":
            raise S3Error("BucketNotEmpty", "The bucket you tried to delete is not empty.", status_code=409, resource=f"/{bucket}")
        return Response(status_code=204)

    async def _list_bucket(bucket: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        _verify_empty_payload_hash_if_present(request, f"/{bucket}")
        bucket_record = get_bucket_or_404(db, bucket)
        prefix = request.query_params.get("prefix", "")
        delimiter = request.query_params.get("delimiter")
        encoding_type = validate_encoding_type(request.query_params.get("encoding-type"))
        max_keys = _parse_max_keys(request, f"/{bucket}")
        list_type = request.query_params.get("list-type")

        if list_type is None:
            marker = request.query_params.get("marker")
            objects = db.list_objects(bucket_record.id, prefix=prefix, after_key=marker)
            page = build_list_page(
                objects=objects,
                prefix=prefix,
                delimiter=delimiter,
                max_keys=max_keys,
                after_key=marker,
                continuation_token=None,
                start_after=None,
                marker=marker,
                encoding_type=encoding_type,
            )
            return list_objects_v1_response(bucket, page)

        if list_type != "2":
            raise S3Error(
                "InvalidArgument",
                "list-type must be 2 when provided.",
                status_code=400,
                resource=f"/{bucket}",
            )

        start_after = request.query_params.get("start-after")
        continuation_token = request.query_params.get("continuation-token")
        if continuation_token:
            after_key = decode_continuation_token(continuation_token)
        else:
            after_key = start_after
        objects = db.list_objects(bucket_record.id, prefix=prefix, after_key=after_key)
        page = build_list_page(
            objects=objects,
            prefix=prefix,
            delimiter=delimiter,
            max_keys=max_keys,
            after_key=after_key,
            continuation_token=continuation_token,
            start_after=start_after,
            marker=None,
            encoding_type=encoding_type,
        )
        return list_objects_v2_response(bucket, page)

    @app.get("/{bucket}")
    async def list_objects(bucket: str, request: Request) -> Response:
        return await _list_bucket(bucket, request)

    @app.get("/{bucket}/")
    async def list_objects_with_slash(bucket: str, request: Request) -> Response:
        return await _list_bucket(bucket, request)

    @app.post("/{bucket}/{key:path}")
    async def object_post(bucket: str, key: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        bucket_record = get_bucket_or_404(db, bucket)
        if "uploads" in request.query_params:
            body = await request.body()
            _verify_payload_hash_if_present(request, hashlib.sha256(body).hexdigest(), f"/{bucket}/{key}")
            upload = db.create_multipart_upload(
                upload_id=uuid.uuid4().hex,
                bucket_id=bucket_record.id,
                key=key,
                content_type=request.headers.get("content-type", "application/octet-stream"),
            )
            return initiate_multipart_upload_response(bucket, key, upload.upload_id)
        upload_id = request.query_params.get("uploadId")
        if upload_id:
            upload = get_upload_or_404(db, upload_id, bucket_record.id, bucket, key)
            body = await request.body()
            _verify_payload_hash_if_present(request, hashlib.sha256(body).hexdigest(), f"/{bucket}/{key}")
            requested_parts = parse_complete_multipart_upload(body)
            stored_parts = {part.part_number: part for part in db.list_multipart_parts(upload_id)}
            part_paths: list[str] = []
            digest = hashlib.md5(usedforsecurity=False)
            size = 0
            for requested in requested_parts:
                stored = stored_parts.get(requested.part_number)
                if stored is None or stored.etag != requested.etag:
                    raise S3Error("InvalidPart", "One or more of the specified parts could not be found.", status_code=400)
                part_paths.append(stored.path)
                size += stored.size
                digest.update(bytes.fromhex(stored.etag))
            assembled = await asyncio.to_thread(storage.assemble_parts, part_paths)
            if assembled.size != size:
                storage.delete(assembled.temp_relpath)
                raise S3Error("InternalError", "Multipart assembly size mismatch.", status_code=500, resource=f"/{bucket}/{key}")
            final_relpath = storage.new_object_relpath()
            multipart_etag = f"{digest.hexdigest()}-{len(requested_parts)}"
            try:
                storage.move_into_place(assembled.temp_relpath, final_relpath)
                old_path = db.complete_multipart_upload(
                    upload_id=upload.upload_id,
                    bucket_id=bucket_record.id,
                    key=key,
                    path=final_relpath,
                    size=size,
                    etag=multipart_etag,
                    content_type=upload.content_type,
                    mtime=now_ts(),
                )
            except Exception:
                storage.delete(assembled.temp_relpath)
                storage.delete(final_relpath)
                raise
            storage.delete(old_path)
            for part_path in part_paths:
                storage.delete(part_path)
            return complete_multipart_upload_response(bucket, key, multipart_etag)
        raise S3Error("NotImplemented", "Unsupported POST operation.", status_code=501, resource=f"/{bucket}/{key}")

    @app.put("/{bucket}/{key:path}")
    async def put_object(bucket: str, key: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        bucket_record = get_bucket_or_404(db, bucket)
        upload_id = request.query_params.get("uploadId")
        part_number_text = request.query_params.get("partNumber")
        if upload_id or part_number_text:
            if not upload_id or not part_number_text:
                raise S3Error(
                    "InvalidRequest",
                    "uploadId and partNumber are both required for UploadPart.",
                    status_code=400,
                    resource=f"/{bucket}/{key}",
                )
            try:
                part_number = int(part_number_text)
            except ValueError as exc:
                raise S3Error("InvalidArgument", "partNumber must be an integer.", status_code=400) from exc
            validate_part_number(part_number)
            get_upload_or_404(db, upload_id, bucket_record.id, bucket, key)
            written = await storage.write_chunks(request.stream(), suffix=".part")
            _verify_payload_hash_if_present(request, written.sha256, f"/{bucket}/{key}")
            final_relpath = storage.new_part_relpath(upload_id, part_number)
            try:
                storage.move_into_place(written.temp_relpath, final_relpath)
                old_path = db.put_multipart_part(upload_id, part_number, final_relpath, written.size, written.etag)
            except Exception:
                storage.delete(written.temp_relpath)
                storage.delete(final_relpath)
                raise
            storage.delete(old_path)
            return Response(status_code=200, headers={"ETag": quote_etag(written.etag)})

        written = await storage.write_chunks(request.stream(), suffix=".object")
        _verify_payload_hash_if_present(request, written.sha256, f"/{bucket}/{key}")
        final_relpath = storage.new_object_relpath()
        try:
            storage.move_into_place(written.temp_relpath, final_relpath)
            old_path = db.put_object(
                bucket_id=bucket_record.id,
                key=key,
                path=final_relpath,
                size=written.size,
                etag=written.etag,
                content_type=request.headers.get("content-type", "application/octet-stream"),
                mtime=now_ts(),
            )
        except Exception:
            storage.delete(written.temp_relpath)
            storage.delete(final_relpath)
            raise
        storage.delete(old_path)
        return Response(status_code=200, headers={"ETag": quote_etag(written.etag)})

    @app.get("/{bucket}/{key:path}")
    async def get_object(bucket: str, key: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        _verify_empty_payload_hash_if_present(request, f"/{bucket}/{key}")
        bucket_record = get_bucket_or_404(db, bucket)
        obj = get_object_or_404(db, bucket_record.id, bucket, key)
        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(obj.size),
            "Content-Type": obj.content_type,
            "ETag": quote_etag(obj.etag),
            "Last-Modified": http_timestamp(obj.mtime),
        }
        range_header = request.headers.get("range")
        if not range_header:
            return StreamingResponse(
                storage.iter_file_range(obj.path, 0, obj.size - 1),
                status_code=200,
                headers=headers,
                media_type=obj.content_type,
            )
        try:
            byte_range = parse_single_range(range_header, obj.size)
        except S3Error as exc:
            response = error_response(
                exc.code,
                exc.message,
                status_code=exc.status_code,
                resource=f"/{bucket}/{key}",
                request_id=getattr(request.state, "request_id", ""),
            )
            response.headers["Content-Range"] = f"bytes */{obj.size}"
            response.headers["Accept-Ranges"] = "bytes"
            return response
        headers["Content-Length"] = str(byte_range.length)
        headers["Content-Range"] = f"bytes {byte_range.start}-{byte_range.end}/{obj.size}"
        return StreamingResponse(
            storage.iter_file_range(obj.path, byte_range.start, byte_range.end),
            status_code=206,
            headers=headers,
            media_type=obj.content_type,
        )

    @app.head("/{bucket}/{key:path}")
    async def head_object(bucket: str, key: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        _verify_empty_payload_hash_if_present(request, f"/{bucket}/{key}")
        bucket_record = get_bucket_or_404(db, bucket)
        obj = get_object_or_404(db, bucket_record.id, bucket, key)
        return Response(
            status_code=200,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(obj.size),
                "Content-Type": obj.content_type,
                "ETag": quote_etag(obj.etag),
                "Last-Modified": http_timestamp(obj.mtime),
            },
        )

    @app.delete("/{bucket}/{key:path}")
    async def delete_object(bucket: str, key: str, request: Request) -> Response:
        validate_bucket_name(bucket)
        _verify_empty_payload_hash_if_present(request, f"/{bucket}/{key}")
        bucket_record = get_bucket_or_404(db, bucket)
        upload_id = request.query_params.get("uploadId")
        if upload_id:
            get_upload_or_404(db, upload_id, bucket_record.id, bucket, key)
            part_paths = db.abort_multipart_upload(upload_id)
            for part_path in part_paths or []:
                storage.delete(part_path)
            return Response(status_code=204)

        path = db.delete_object(bucket_record.id, key)
        storage.delete(path)
        return Response(status_code=204)

    return app
