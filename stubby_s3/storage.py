from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterable, Iterator

from .config import Config


@dataclass(slots=True)
class StreamWriteResult:
    temp_relpath: str
    size: int
    etag: str
    sha256: str


@dataclass(slots=True)
class AssembleResult:
    temp_relpath: str
    size: int


class Storage:
    def __init__(self, config: Config) -> None:
        self.config = config

    def init(self) -> None:
        self.config.ensure_dirs()

    def absolute_path(self, relpath: str) -> Path:
        return self.config.data_dir / relpath

    def new_object_relpath(self) -> str:
        object_id = uuid.uuid4().hex
        relpath = Path("objects") / object_id[:2] / object_id[2:4] / f"{object_id}.bin"
        self.absolute_path(str(relpath)).parent.mkdir(parents=True, exist_ok=True)
        return str(relpath)

    def new_part_relpath(self, upload_id: str, part_number: int) -> str:
        shard = hashlib.sha256(upload_id.encode("utf-8")).hexdigest()
        relpath = (
            Path("multipart")
            / shard[:2]
            / shard[2:4]
            / upload_id
            / f"{part_number:05d}-{uuid.uuid4().hex}.part"
        )
        self.absolute_path(str(relpath)).parent.mkdir(parents=True, exist_ok=True)
        return str(relpath)

    def create_temp_file(self, *, suffix: str = ".tmp") -> tuple[Path, str]:
        fd, temp_name = tempfile.mkstemp(dir=self.config.tmp_dir, prefix="stubby-", suffix=suffix)
        os.close(fd)
        temp_path = Path(temp_name)
        return temp_path, str(temp_path.relative_to(self.config.data_dir))

    async def write_chunks(self, chunks: AsyncIterable[bytes], *, suffix: str = ".tmp") -> StreamWriteResult:
        temp_path, temp_relpath = self.create_temp_file(suffix=suffix)
        md5 = hashlib.md5(usedforsecurity=False)
        sha256 = hashlib.sha256()
        size = 0
        try:
            with temp_path.open("wb") as handle:
                async for chunk in chunks:
                    if not chunk:
                        continue
                    handle.write(chunk)
                    size += len(chunk)
                    md5.update(chunk)
                    sha256.update(chunk)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        return StreamWriteResult(
            temp_relpath=temp_relpath,
            size=size,
            etag=md5.hexdigest(),
            sha256=sha256.hexdigest(),
        )

    def move_into_place(self, temp_relpath: str, final_relpath: str) -> None:
        temp_path = self.absolute_path(temp_relpath)
        final_path = self.absolute_path(final_relpath)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(temp_path, final_path)

    def delete(self, relpath: str | None) -> None:
        if not relpath:
            return
        path = self.absolute_path(relpath)
        path.unlink(missing_ok=True)
        self._prune_empty_parents(path.parent)

    def assemble_parts(self, part_relpaths: list[str]) -> AssembleResult:
        temp_path, temp_relpath = self.create_temp_file(suffix=".complete")
        total = 0
        try:
            with temp_path.open("wb") as out_handle:
                for relpath in part_relpaths:
                    with self.absolute_path(relpath).open("rb") as in_handle:
                        copied = shutil.copyfileobj(in_handle, out_handle, length=1024 * 1024)
                        if copied is not None:
                            total += copied
                        else:
                            total += self.absolute_path(relpath).stat().st_size
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
        return AssembleResult(temp_relpath=temp_relpath, size=total)

    def iter_file_range(self, relpath: str, start: int, end: int, *, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
        with self.absolute_path(relpath).open("rb") as handle:
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                data = handle.read(min(chunk_size, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    def _prune_empty_parents(self, path: Path) -> None:
        stop = self.config.data_dir
        current = path
        while current != stop and current != current.parent:
            try:
                current.rmdir()
            except OSError:
                break
            current = current.parent
