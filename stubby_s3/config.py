from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

AUTH_MODES = ("required", "optional", "disabled")


@dataclass(slots=True)
class Config:
    data_dir: Path
    bind_host: str = "127.0.0.1"
    bind_port: int = 9000
    region: str = "us-east-1"
    service: str = "s3"
    max_clock_skew_seconds: int = 900
    auth_mode: str = "required"

    def __post_init__(self) -> None:
        if self.auth_mode not in AUTH_MODES:
            raise ValueError(f"auth_mode must be one of {', '.join(AUTH_MODES)}")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "stubby.db"

    @property
    def objects_dir(self) -> Path:
        return self.data_dir / "objects"

    @property
    def multipart_dir(self) -> Path:
        return self.data_dir / "multipart"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.objects_dir, self.multipart_dir, self.tmp_dir):
            path.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_env(
        cls,
        *,
        data_dir: str | Path | None = None,
        bind_host: str | None = None,
        bind_port: int | None = None,
        region: str | None = None,
        max_clock_skew_seconds: int | None = None,
        auth_mode: str | None = None,
    ) -> "Config":
        env_data_dir = os.getenv("STUBBY_S3_DATA_DIR", "./data")
        env_bind = os.getenv("STUBBY_S3_BIND", "127.0.0.1:9000")
        host, _, port_text = env_bind.partition(":")
        return cls(
            data_dir=Path(data_dir or env_data_dir).resolve(),
            bind_host=bind_host or host or "127.0.0.1",
            bind_port=bind_port or int(port_text or "9000"),
            region=region or os.getenv("STUBBY_S3_REGION", "us-east-1"),
            max_clock_skew_seconds=max_clock_skew_seconds
            or int(os.getenv("STUBBY_S3_MAX_CLOCK_SKEW", "900")),
            auth_mode=auth_mode or os.getenv("STUBBY_S3_AUTH_MODE", "required"),
        )
