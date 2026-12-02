"""Transport abstraction for local, FTP, and SFTP file transfers."""

from __future__ import annotations

import errno
import ftplib
import shutil
from abc import ABC, abstractmethod
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Self

import paramiko

if TYPE_CHECKING:
    from .config import DestinationConfig, SourceConfig

PART_SUFFIX = ".part"


def _to_posix(path: str | Path) -> str:
    return PurePosixPath(str(path).replace("\\", "/")).as_posix()


class Transport(ABC):
    """Unified file transfer interface for local, FTP, and SFTP."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    @abstractmethod
    def close(self) -> None:
        """Close any underlying connections."""

    @abstractmethod
    def size(self, path: str | Path) -> int | None:
        """Return file size in bytes, or None if the file does not exist."""

    def exists(self, path: str | Path) -> bool:
        """Return True if the remote/local file exists."""
        return self.size(path) is not None

    @abstractmethod
    def download(self, remote_path: str | Path, local_path: Path) -> Path:
        """Download remote_path to local_path atomically via a .part file."""

    @abstractmethod
    def upload(self, local_path: Path, remote_path: str | Path) -> None:
        """Upload local_path to remote_path atomically via a .part file."""


class LocalTransport(Transport):
    """Filesystem-backed transport."""

    def close(self) -> None:
        return None

    def size(self, path: str | Path) -> int | None:
        p = Path(path)
        if not p.is_file():
            return None
        return p.stat().st_size

    def download(self, remote_path: str | Path, local_path: Path) -> Path:
        src = Path(remote_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source file not found: {src}")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = local_path.with_name(local_path.name + PART_SUFFIX)
        try:
            shutil.copy2(src, tmp)
            tmp.replace(local_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return local_path

    def upload(self, local_path: Path, remote_path: str | Path) -> None:
        if not local_path.is_file():
            raise FileNotFoundError(f"Local file not found: {local_path}")
        dst = Path(remote_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + PART_SUFFIX)
        try:
            shutil.copy2(local_path, tmp)
            tmp.replace(dst)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise


class FTPTransport(Transport):
    """FTP transport using Python's standard ftplib."""

    def __init__(
        self,
        host: str,
        port: int = 21,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 30.0,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._ftp: ftplib.FTP | None = None

    def _connect(self) -> ftplib.FTP:
        if self._ftp is None:
            ftp = ftplib.FTP()
            ftp.connect(self.host, self.port, timeout=self.timeout)
            ftp.login(self.username or "anonymous", self.password or "")
            self._ftp = ftp
        return self._ftp

    def _makedirs(self, remote_dir: PurePosixPath) -> None:
        ftp = self._connect()
        parts = remote_dir.parts
        if not parts:
            return
        current = PurePosixPath("/") if remote_dir.is_absolute() else PurePosixPath(".")
        for part in parts:
            if part in ("/", "."):
                continue
            current = current / part
            posix = current.as_posix()
            try:
                ftp.mkd(posix)
            except ftplib.error_perm:
                # Directory likely already exists; verify by cwd
                orig = ftp.pwd()
                try:
                    ftp.cwd(posix)
                finally:
                    ftp.cwd(orig)

    def close(self) -> None:
        if self._ftp is not None:
            try:
                self._ftp.quit()
            except (*ftplib.all_errors, OSError):
                self._ftp.close()
            finally:
                self._ftp = None

    def size(self, path: str | Path) -> int | None:
        ftp = self._connect()
        posix = _to_posix(path)
        try:
            ftp.voidcmd("TYPE I")
            return ftp.size(posix)
        except ftplib.error_perm:
            return None

    def download(self, remote_path: str | Path, local_path: Path) -> Path:
        ftp = self._connect()
        posix = _to_posix(remote_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = local_path.with_name(local_path.name + PART_SUFFIX)
        try:
            with open(tmp, "wb") as f:
                ftp.retrbinary(f"RETR {posix}", f.write)
            tmp.replace(local_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return local_path

    def upload(self, local_path: Path, remote_path: str | Path) -> None:
        if not local_path.is_file():
            raise FileNotFoundError(f"Local file not found: {local_path}")
        ftp = self._connect()
        posix = _to_posix(remote_path)
        self._makedirs(PurePosixPath(posix).parent)
        tmp_remote = f"{posix}{PART_SUFFIX}"
        with open(local_path, "rb") as f:
            ftp.storbinary(f"STOR {tmp_remote}", f)
        ftp.rename(tmp_remote, posix)


class SFTPTransport(Transport):
    """SFTP transport using paramiko."""

    def __init__(
        self,
        host: str,
        port: int = 22,
        username: str | None = None,
        password: str | None = None,
        timeout: float = 30.0,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._ssh: paramiko.SSHClient | None = None
        self._sftp: paramiko.SFTPClient | None = None

    def _connect(self) -> paramiko.SFTPClient:
        if self._sftp is None:
            ssh = paramiko.SSHClient()
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            ssh.connect(
                hostname=self.host,
                port=self.port,
                username=self.username,
                password=self.password,
                timeout=self.timeout,
            )
            self._ssh = ssh
            self._sftp = ssh.open_sftp()
        return self._sftp

    def _makedirs(self, remote_dir: PurePosixPath) -> None:
        sftp = self._connect()
        parts = remote_dir.parts
        if not parts:
            return
        current = PurePosixPath("/") if remote_dir.is_absolute() else PurePosixPath(".")
        for part in parts:
            if part in ("/", "."):
                continue
            current = current / part
            posix = current.as_posix()
            try:
                sftp.stat(posix)
            except OSError as e:
                if e.errno == errno.ENOENT or isinstance(e, FileNotFoundError):
                    sftp.mkdir(posix)
                else:
                    raise

    def close(self) -> None:
        if self._sftp is not None:
            try:
                self._sftp.close()
            finally:
                self._sftp = None
        if self._ssh is not None:
            try:
                self._ssh.close()
            finally:
                self._ssh = None

    def size(self, path: str | Path) -> int | None:
        sftp = self._connect()
        posix = _to_posix(path)
        try:
            return sftp.stat(posix).st_size
        except FileNotFoundError:
            return None
        except OSError as e:
            if e.errno == errno.ENOENT:
                return None
            raise

    def download(self, remote_path: str | Path, local_path: Path) -> Path:
        sftp = self._connect()
        posix = _to_posix(remote_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = local_path.with_name(local_path.name + PART_SUFFIX)
        try:
            sftp.get(posix, str(tmp))
            tmp.replace(local_path)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
        return local_path

    def upload(self, local_path: Path, remote_path: str | Path) -> None:
        if not local_path.is_file():
            raise FileNotFoundError(f"Local file not found: {local_path}")
        sftp = self._connect()
        posix = _to_posix(remote_path)
        self._makedirs(PurePosixPath(posix).parent)
        tmp_remote = f"{posix}{PART_SUFFIX}"
        sftp.put(str(local_path), tmp_remote)
        sftp.posix_rename(tmp_remote, posix)


def build_transport(cfg: SourceConfig | DestinationConfig) -> Transport:
    """Instantiate the appropriate Transport for a SourceConfig or DestinationConfig."""
    if cfg.transport == "local":
        return LocalTransport()
    if cfg.transport == "ftp":
        if not cfg.host:
            raise ValueError("FTP transport requires 'host'")
        return FTPTransport(
            host=cfg.host,
            port=cfg.port or 21,
            username=cfg.username,
            password=cfg.password,
        )
    if cfg.transport == "sftp":
        if not cfg.host:
            raise ValueError("SFTP transport requires 'host'")
        return SFTPTransport(
            host=cfg.host,
            port=cfg.port or 22,
            username=cfg.username,
            password=cfg.password,
        )
    raise ValueError(f"Unsupported transport: {cfg.transport!r}")
