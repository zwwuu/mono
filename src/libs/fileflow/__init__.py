"""Public API for the fileflow library."""

from .config import AppConfig, ConfigError
from .context import Context
from .manifest import MANIFEST_VERSION, Kind, Manifest, dir_fingerprint, file_fingerprint
from .persistence import NullTaskRepository, TaskRepository, build_repository
from .transport import LocalTransport, Transport, TransportKind, build_transport

__version__ = "1.0.0"

__all__ = [
    "MANIFEST_VERSION",
    "AppConfig",
    "ConfigError",
    "Context",
    "Kind",
    "LocalTransport",
    "Manifest",
    "NullTaskRepository",
    "TaskRepository",
    "Transport",
    "TransportKind",
    "build_repository",
    "build_transport",
    "dir_fingerprint",
    "file_fingerprint",
]
