"""Public API for the fileflow library."""

from .config import AppConfig, ConfigError
from .context import Context
from .manifest import MANIFEST_VERSION, Manifest, entry_from_dir, entry_from_file, tree_fingerprint
from .persistence import NullTaskRepository, TaskRepository, build_repository
from .transport import LocalTransport, Transport, build_transport

__version__ = "1.0.0"

__all__ = [
    "MANIFEST_VERSION",
    "AppConfig",
    "ConfigError",
    "Context",
    "LocalTransport",
    "Manifest",
    "NullTaskRepository",
    "TaskRepository",
    "Transport",
    "build_repository",
    "build_transport",
    "entry_from_dir",
    "entry_from_file",
    "tree_fingerprint",
]
