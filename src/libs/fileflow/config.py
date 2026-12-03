"""Parser for the fileflow job config. Standard library only."""
from dataclasses import dataclass, field
from pathlib import Path

from .context import Context

TRANSPORTS = {"local", "ftp", "sftp"}


class ConfigError(Exception):
    pass


def _validate_transport(transport: str) -> str:
    if transport not in TRANSPORTS:
        raise ConfigError(f"Unknown transport {transport}, expected one of {sorted(TRANSPORTS)}")
    return transport


def _required(data: dict, key: str, where: str):
    if key not in data:
        raise ConfigError(f"{where}: missing required key: {key!r}")
    return data[key]


# ── File ──────────────────────────────────────────────────────────────


@dataclass
class FileConfig:
    path: str
    resolved_path: Path
    optional: bool = False

    @classmethod
    def from_dict(cls, data: dict, transport: str, ctx: Context | None = None) -> FileConfig:
        ctx = ctx or Context()
        path = _required(data, "path", "FileConfig")
        resolved_path = Path(ctx.render(path))
        if transport == "local":
            resolved_path = ctx.resolve_local_path(Path(path))

        return cls(
            path=path,
            resolved_path=resolved_path,
            optional=data.get("optional", False),
        )

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "resolved_path": str(self.resolved_path),
            "optional": self.optional,
        }


@dataclass
class DirectoryConfig:
    path: str
    resolved_path: Path
    optional: bool = False

    @classmethod
    def from_dict(cls, data: dict, transport: str, ctx: Context | None = None) -> DirectoryConfig:
        ctx = ctx or Context()
        path = _required(data, "path", "DirectoryConfig")
        resolved_path = Path(ctx.render(path))
        if transport == "local":
            resolved_path = ctx.resolve_local_path(Path(path))

        return cls(
            path=path,
            resolved_path=resolved_path,
            optional=data.get("optional", False),
        )

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "resolved_path": str(self.resolved_path),
            "optional": self.optional,
        }


# ── Source ────────────────────────────────────────────────────────────


@dataclass
class SourceConfig:
    transport: str
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    files: list[FileConfig] = field(default_factory=list)
    directories: list[DirectoryConfig] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict, ctx: Context | None = None) -> SourceConfig:
        ctx = ctx or Context()
        transport = _validate_transport(_required(data, "transport", "SourceConfig"))
        files = [FileConfig.from_dict(f, transport, ctx) for f in data.get("files", [])]
        directories = [DirectoryConfig.from_dict(d, transport, ctx) for d in data.get("directories", [])]

        return cls(
            transport=transport,
            host=data.get("host"),
            port=data.get("port"),
            username=data.get("username"),
            password=data.get("password"),
            files=files,
            directories=directories,
        )

    def to_dict(self) -> dict:
        return {
            "transport": self.transport,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "password": "****" if self.password else None,
            "files": [f.to_dict() for f in self.files],
            "directories": [d.to_dict() for d in self.directories],
        }


# ── Staging ───────────────────────────────────────────────────────────


@dataclass
class StagingConfig:
    directory: str
    resolved_path: Path
    transport: str = "local"

    @classmethod
    def from_dict(cls, data: dict, ctx: Context | None = None) -> StagingConfig:
        ctx = ctx or Context()
        transport = data.get("transport", "local")
        if transport != "local":
            raise ConfigError("Staging must use 'local' transport")

        directory = _required(data, "directory", "StagingConfig")
        resolved_path = ctx.resolve_local_path(Path(directory))

        return cls(
            transport=transport,
            directory=directory,
            resolved_path=resolved_path,
        )

    def to_dict(self) -> dict:
        return {
            "transport": self.transport,
            "directory": self.directory,
            "resolved_path": str(self.resolved_path),
        }


# ── Destination ───────────────────────────────────────────────────────


@dataclass
class DestinationConfig:
    transport: str
    directory: str
    resolved_path: Path
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None

    @classmethod
    def from_dict(cls, data: dict, ctx: Context | None = None) -> DestinationConfig:
        ctx = ctx or Context()
        transport = _validate_transport(_required(data, "transport", "DestinationConfig"))
        directory = _required(data, "directory", "DestinationConfig")
        resolved_path = Path(ctx.render(directory))
        if transport == "local":
            resolved_path = ctx.resolve_local_path(resolved_path)

        return cls(
            transport=transport,
            directory=directory,
            resolved_path=resolved_path,
            host=data.get("host"),
            port=data.get("port"),
            username=data.get("username"),
            password=data.get("password"),
        )

    def to_dict(self) -> dict:
        return {
            "transport": self.transport,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "password": "****" if self.password else None,
            "directory": self.directory,
            "resolved_path": str(self.resolved_path),
        }


# ── Top-level ─────────────────────────────────────────────────────────

@dataclass
class AppConfig:
    job: str
    ledger_db: str
    staging: StagingConfig
    source: SourceConfig
    destination: DestinationConfig

    @classmethod
    def from_dict(cls, data: dict, ctx: Context | None = None) -> AppConfig:
        ctx = ctx or Context()

        return cls(
            job=_required(data, "job", "AppConfig"),
            ledger_db=_required(data, "ledger_db", "AppConfig"),
            staging=StagingConfig.from_dict(_required(data, "staging", "AppConfig"), ctx),
            source=SourceConfig.from_dict(_required(data, "source", "AppConfig"), ctx),
            destination=DestinationConfig.from_dict(_required(data, "destination", "AppConfig"), ctx),
        )

    def to_dict(self) -> dict:
        return {
            "job": self.job,
            "ledger_db": self.ledger_db,
            "staging": self.staging.to_dict(),
            "source": self.source.to_dict(),
            "destination": self.destination.to_dict(),
        }
