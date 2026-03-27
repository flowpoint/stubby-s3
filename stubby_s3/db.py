from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


def now_ts() -> int:
    return int(time.time())


@dataclass(slots=True)
class AccessKeyRecord:
    access_key_id: str
    secret_key: str
    enabled: bool
    created_at: int


@dataclass(slots=True)
class BucketRecord:
    id: int
    name: str
    created_at: int


@dataclass(slots=True)
class ObjectRecord:
    id: int
    bucket_id: int
    key: str
    path: str
    size: int
    etag: str
    content_type: str
    mtime: int


@dataclass(slots=True)
class MultipartUploadRecord:
    upload_id: str
    bucket_id: int
    key: str
    content_type: str
    created_at: int


@dataclass(slots=True)
class MultipartPartRecord:
    upload_id: str
    part_number: int
    path: str
    size: int
    etag: str


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
        finally:
            conn.close()

    def init(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS access_keys (
                    access_key_id TEXT PRIMARY KEY,
                    secret_key TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS buckets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    created_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS objects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bucket_id INTEGER NOT NULL REFERENCES buckets(id) ON DELETE CASCADE,
                    key TEXT NOT NULL,
                    path TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    etag TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    mtime INTEGER NOT NULL,
                    UNIQUE(bucket_id, key)
                );

                CREATE INDEX IF NOT EXISTS idx_objects_bucket_key
                ON objects(bucket_id, key);

                CREATE TABLE IF NOT EXISTS multipart_uploads (
                    upload_id TEXT PRIMARY KEY,
                    bucket_id INTEGER NOT NULL REFERENCES buckets(id) ON DELETE CASCADE,
                    key TEXT NOT NULL,
                    content_type TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_multipart_uploads_bucket_key
                ON multipart_uploads(bucket_id, key);

                CREATE TABLE IF NOT EXISTS multipart_parts (
                    upload_id TEXT NOT NULL REFERENCES multipart_uploads(upload_id) ON DELETE CASCADE,
                    part_number INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    etag TEXT NOT NULL,
                    PRIMARY KEY(upload_id, part_number)
                );
                """
            )

    def create_access_key(
        self,
        access_key_id: str,
        secret_key: str,
        *,
        enabled: bool = True,
    ) -> AccessKeyRecord:
        created_at = now_ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO access_keys(access_key_id, secret_key, enabled, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (access_key_id, secret_key, 1 if enabled else 0, created_at),
            )
            conn.commit()
        return AccessKeyRecord(access_key_id, secret_key, enabled, created_at)

    def list_access_keys(self) -> list[AccessKeyRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT access_key_id, secret_key, enabled, created_at
                FROM access_keys
                ORDER BY access_key_id
                """
            ).fetchall()
        return [self._access_key_from_row(row) for row in rows]

    def get_access_key(self, access_key_id: str) -> AccessKeyRecord | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT access_key_id, secret_key, enabled, created_at
                FROM access_keys
                WHERE access_key_id = ?
                """,
                (access_key_id,),
            ).fetchone()
        if row is None:
            return None
        return self._access_key_from_row(row)

    def create_bucket(self, name: str) -> BucketRecord | None:
        created_at = now_ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = conn.execute(
                    "INSERT INTO buckets(name, created_at) VALUES (?, ?)",
                    (name, created_at),
                )
            except sqlite3.IntegrityError:
                conn.rollback()
                return None
            conn.commit()
            bucket_id = int(cursor.lastrowid)
        return BucketRecord(bucket_id, name, created_at)

    def get_bucket(self, name: str) -> BucketRecord | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, name, created_at FROM buckets WHERE name = ?",
                (name,),
            ).fetchone()
        if row is None:
            return None
        return BucketRecord(int(row["id"]), str(row["name"]), int(row["created_at"]))

    def delete_bucket(self, name: str) -> str:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            bucket = conn.execute(
                "SELECT id, name, created_at FROM buckets WHERE name = ?",
                (name,),
            ).fetchone()
            if bucket is None:
                conn.rollback()
                return "missing"
            bucket_id = int(bucket["id"])
            objects_count = conn.execute(
                "SELECT COUNT(*) FROM objects WHERE bucket_id = ?",
                (bucket_id,),
            ).fetchone()[0]
            uploads_count = conn.execute(
                "SELECT COUNT(*) FROM multipart_uploads WHERE bucket_id = ?",
                (bucket_id,),
            ).fetchone()[0]
            if objects_count or uploads_count:
                conn.rollback()
                return "not_empty"
            conn.execute("DELETE FROM buckets WHERE id = ?", (bucket_id,))
            conn.commit()
        return "deleted"

    def list_objects(
        self,
        bucket_id: int,
        *,
        prefix: str = "",
        after_key: str | None = None,
    ) -> list[ObjectRecord]:
        params: list[object] = [bucket_id]
        where = ["bucket_id = ?"]
        if prefix:
            where.append("key >= ? AND key < ?")
            params.extend([prefix, prefix + "\uffff"])
        if after_key is not None:
            where.append("key > ?")
            params.append(after_key)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, bucket_id, key, path, size, etag, content_type, mtime
                FROM objects
                WHERE {" AND ".join(where)}
                ORDER BY key
                """,
                params,
            ).fetchall()
        return [self._object_from_row(row) for row in rows]

    def get_object(self, bucket_id: int, key: str) -> ObjectRecord | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT id, bucket_id, key, path, size, etag, content_type, mtime
                FROM objects
                WHERE bucket_id = ? AND key = ?
                """,
                (bucket_id, key),
            ).fetchone()
        if row is None:
            return None
        return self._object_from_row(row)

    def put_object(
        self,
        bucket_id: int,
        key: str,
        path: str,
        size: int,
        etag: str,
        content_type: str,
        mtime: int,
    ) -> str | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT path FROM objects WHERE bucket_id = ? AND key = ?",
                (bucket_id, key),
            ).fetchone()
            old_path = None if row is None else str(row["path"])
            conn.execute(
                """
                INSERT INTO objects(bucket_id, key, path, size, etag, content_type, mtime)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bucket_id, key) DO UPDATE SET
                    path = excluded.path,
                    size = excluded.size,
                    etag = excluded.etag,
                    content_type = excluded.content_type,
                    mtime = excluded.mtime
                """,
                (bucket_id, key, path, size, etag, content_type, mtime),
            )
            conn.commit()
        return old_path

    def delete_object(self, bucket_id: int, key: str) -> str | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT path FROM objects WHERE bucket_id = ? AND key = ?",
                (bucket_id, key),
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            path = str(row["path"])
            conn.execute(
                "DELETE FROM objects WHERE bucket_id = ? AND key = ?",
                (bucket_id, key),
            )
            conn.commit()
        return path

    def create_multipart_upload(
        self,
        upload_id: str,
        bucket_id: int,
        key: str,
        content_type: str,
    ) -> MultipartUploadRecord:
        created_at = now_ts()
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO multipart_uploads(upload_id, bucket_id, key, content_type, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (upload_id, bucket_id, key, content_type, created_at),
            )
            conn.commit()
        return MultipartUploadRecord(upload_id, bucket_id, key, content_type, created_at)

    def get_multipart_upload(self, upload_id: str) -> MultipartUploadRecord | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT upload_id, bucket_id, key, content_type, created_at
                FROM multipart_uploads
                WHERE upload_id = ?
                """,
                (upload_id,),
            ).fetchone()
        if row is None:
            return None
        return MultipartUploadRecord(
            str(row["upload_id"]),
            int(row["bucket_id"]),
            str(row["key"]),
            str(row["content_type"]),
            int(row["created_at"]),
        )

    def put_multipart_part(
        self,
        upload_id: str,
        part_number: int,
        path: str,
        size: int,
        etag: str,
    ) -> str | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT path FROM multipart_parts
                WHERE upload_id = ? AND part_number = ?
                """,
                (upload_id, part_number),
            ).fetchone()
            old_path = None if row is None else str(row["path"])
            conn.execute(
                """
                INSERT INTO multipart_parts(upload_id, part_number, path, size, etag)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(upload_id, part_number) DO UPDATE SET
                    path = excluded.path,
                    size = excluded.size,
                    etag = excluded.etag
                """,
                (upload_id, part_number, path, size, etag),
            )
            conn.commit()
        return old_path

    def list_multipart_parts(self, upload_id: str) -> list[MultipartPartRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT upload_id, part_number, path, size, etag
                FROM multipart_parts
                WHERE upload_id = ?
                ORDER BY part_number
                """,
                (upload_id,),
            ).fetchall()
        return [self._multipart_part_from_row(row) for row in rows]

    def abort_multipart_upload(self, upload_id: str) -> list[str] | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            upload = conn.execute(
                "SELECT upload_id FROM multipart_uploads WHERE upload_id = ?",
                (upload_id,),
            ).fetchone()
            if upload is None:
                conn.rollback()
                return None
            rows = conn.execute(
                "SELECT path FROM multipart_parts WHERE upload_id = ?",
                (upload_id,),
            ).fetchall()
            part_paths = [str(row["path"]) for row in rows]
            conn.execute("DELETE FROM multipart_uploads WHERE upload_id = ?", (upload_id,))
            conn.commit()
        return part_paths

    def complete_multipart_upload(
        self,
        upload_id: str,
        bucket_id: int,
        key: str,
        path: str,
        size: int,
        etag: str,
        content_type: str,
        mtime: int,
    ) -> str | None:
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            upload = conn.execute(
                """
                SELECT upload_id FROM multipart_uploads
                WHERE upload_id = ? AND bucket_id = ? AND key = ?
                """,
                (upload_id, bucket_id, key),
            ).fetchone()
            if upload is None:
                conn.rollback()
                return None
            row = conn.execute(
                "SELECT path FROM objects WHERE bucket_id = ? AND key = ?",
                (bucket_id, key),
            ).fetchone()
            old_path = None if row is None else str(row["path"])
            conn.execute(
                """
                INSERT INTO objects(bucket_id, key, path, size, etag, content_type, mtime)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bucket_id, key) DO UPDATE SET
                    path = excluded.path,
                    size = excluded.size,
                    etag = excluded.etag,
                    content_type = excluded.content_type,
                    mtime = excluded.mtime
                """,
                (bucket_id, key, path, size, etag, content_type, mtime),
            )
            conn.execute("DELETE FROM multipart_uploads WHERE upload_id = ?", (upload_id,))
            conn.commit()
        return old_path

    @staticmethod
    def _access_key_from_row(row: sqlite3.Row) -> AccessKeyRecord:
        return AccessKeyRecord(
            str(row["access_key_id"]),
            str(row["secret_key"]),
            bool(row["enabled"]),
            int(row["created_at"]),
        )

    @staticmethod
    def _object_from_row(row: sqlite3.Row) -> ObjectRecord:
        return ObjectRecord(
            int(row["id"]),
            int(row["bucket_id"]),
            str(row["key"]),
            str(row["path"]),
            int(row["size"]),
            str(row["etag"]),
            str(row["content_type"]),
            int(row["mtime"]),
        )

    @staticmethod
    def _multipart_part_from_row(row: sqlite3.Row) -> MultipartPartRecord:
        return MultipartPartRecord(
            str(row["upload_id"]),
            int(row["part_number"]),
            str(row["path"]),
            int(row["size"]),
            str(row["etag"]),
        )
