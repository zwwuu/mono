"""Tests for the directory source: config validation, recursive
listing, and the uploader end-to-end (copy the whole directory,
one manifest entry, tree-fingerprint dedup)."""

import ftplib
import json
import stat
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apps.rsa_uploader.rsa_uploader import RSAUploader
from libs.fileflow.config import ConfigError, SourceConfig
from libs.fileflow.context import Context
from libs.fileflow.entities import Status
from libs.fileflow.manifest import Kind, Manifest
from libs.fileflow.persistence import TaskRepository
from libs.fileflow.transport import FTPTransport, LocalTransport, SFTPTransport


def test_source_directory_config_loads():
    ctx = Context(year="2026", month="12", day="01", client="acme")
    cfg = SourceConfig.from_dict(
        {
            "transport": "ftp",
            "host": "ftp.example.com",
            "directories": [{"path": "/inbox/{client}"}],
        },
        ctx,
    )
    assert cfg.directories[0].path == "/inbox/{client}"
    assert cfg.directories[0].resolved_path == Path("/inbox/acme")
    assert cfg.files == []


def test_source_files_and_directories_together():
    cfg = SourceConfig.from_dict(
        {
            "transport": "local",
            "files": [{"path": "a.txt"}],
            "directories": [{"path": "/inbox"}],
        }
    )
    assert len(cfg.files) == 1
    assert len(cfg.directories) == 1


def test_source_neither_files_nor_directories():
    with pytest.raises(ConfigError, match="at least one of 'files' and 'directories'"):
        SourceConfig.from_dict({"transport": "local"})


def test_source_singular_directory_rejected():
    # The round-6 singular key was replaced by "directories"; a stale
    # config must fail loud, not silently drop the directory.
    with pytest.raises(ConfigError, match="'directory' was replaced by 'directories'"):
        SourceConfig.from_dict({"transport": "local", "directory": "/inbox"})


def test_local_transport_list_tree(tmp_path: Path):
    base = tmp_path / "inbox"
    (base / "sub" / "deep").mkdir(parents=True)
    (base / "a.csv").write_text("a\n", encoding="utf-8")
    (base / "sub" / "b.csv").write_text("b\n", encoding="utf-8")
    (base / "sub" / "deep" / "c.csv").write_text("c\n", encoding="utf-8")
    (base / "empty").mkdir()  # empty dir: no files, contributes nothing

    with LocalTransport() as t:
        assert t.list_tree(base) == ["a.csv", "sub/b.csv", "sub/deep/c.csv"]
        with pytest.raises(FileNotFoundError):
            t.list_tree(tmp_path / "nope")


def test_ftp_transport_list_tree_mlsd():
    mock_ftp = MagicMock()
    mock_ftp.pwd.return_value = "/"

    def fake_mlsd(path):
        if path == "/inbox":
            return [("a.csv", {"type": "file"}), ("sub", {"type": "dir"})]
        if path == "/inbox/sub":
            return [("b.csv", {"type": "file"})]
        raise AssertionError(f"unexpected mlsd path: {path}")

    mock_ftp.mlsd.side_effect = fake_mlsd

    with (
        patch("libs.fileflow.transport.ftplib.FTP", return_value=mock_ftp),
        FTPTransport(host="ftp.example.com") as t,
    ):
        assert t.list_tree("/inbox") == ["a.csv", "sub/b.csv"]


def test_ftp_transport_list_tree_nlst_fallback():
    mock_ftp = MagicMock()
    mock_ftp.pwd.return_value = "/"
    mock_ftp.mlsd.side_effect = ftplib.error_perm("MLSD not supported")

    def fake_nlst(path):
        if path == "/inbox":
            return ["a.csv", "sub"]
        if path == "/inbox/sub":
            return ["/inbox/sub/b.csv"]
        raise AssertionError(f"unexpected nlst path: {path}")

    mock_ftp.nlst.side_effect = fake_nlst

    def fake_size(path):
        if path in ("/inbox/a.csv", "/inbox/sub/b.csv"):
            return 1
        raise ftplib.error_perm("not a file")

    mock_ftp.size.side_effect = fake_size

    with (
        patch("libs.fileflow.transport.ftplib.FTP", return_value=mock_ftp),
        FTPTransport(host="ftp.example.com") as t,
    ):
        assert t.list_tree("/inbox") == ["a.csv", "sub/b.csv"]


def test_sftp_transport_list_tree():
    mock_sftp = MagicMock()

    def fake_attr(name, is_dir):
        attr = MagicMock()
        attr.filename = name
        attr.st_mode = stat.S_IFDIR if is_dir else stat.S_IFREG
        return attr

    def fake_listdir(path):
        if path == "/inbox":
            return [fake_attr("a.csv", False), fake_attr("sub", True)]
        if path == "/inbox/sub":
            return [fake_attr("b.csv", False)]
        raise AssertionError(f"unexpected listdir path: {path}")

    mock_sftp.listdir_attr.side_effect = fake_listdir

    mock_ssh = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp

    with (
        patch("paramiko.SSHClient", return_value=mock_ssh),
        SFTPTransport(host="sftp.example.com") as t,
    ):
        assert t.list_tree("/inbox") == ["a.csv", "sub/b.csv"]


def test_local_transport_is_dir(tmp_path: Path):
    base = tmp_path / "inbox"
    base.mkdir()
    (base / "a.csv").write_text("a\n", encoding="utf-8")

    with LocalTransport() as t:
        assert t.is_dir(base) is True
        assert t.is_dir(base / "a.csv") is False
        assert t.is_dir(tmp_path / "nope") is False


def test_ftp_transport_is_dir():
    mock_ftp = MagicMock()
    mock_ftp.pwd.return_value = "/"

    def fake_cwd(path):
        if path not in ("/", "/inbox"):
            raise ftplib.error_perm("550 No such file or directory")

    mock_ftp.cwd.side_effect = fake_cwd

    with (
        patch("libs.fileflow.transport.ftplib.FTP", return_value=mock_ftp),
        FTPTransport(host="ftp.example.com") as t,
    ):
        assert t.is_dir("/inbox") is True
        assert t.is_dir("/inbox/a.csv") is False
        assert t.is_dir("/nope") is False


def test_sftp_transport_is_dir():
    mock_sftp = MagicMock()

    def fake_stat(path):
        attr = MagicMock()
        if path == "/inbox":
            attr.st_mode = stat.S_IFDIR
            return attr
        if path == "/inbox/a.csv":
            attr.st_mode = stat.S_IFREG
            return attr
        raise FileNotFoundError(path)

    mock_sftp.stat.side_effect = fake_stat

    mock_ssh = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp

    with (
        patch("paramiko.SSHClient", return_value=mock_ssh),
        SFTPTransport(host="sftp.example.com") as t,
    ):
        assert t.is_dir("/inbox") is True
        assert t.is_dir("/inbox/a.csv") is False
        assert t.is_dir("/nope") is False


def _write_dir_config(tmp_path: Path, src_dir: Path, staging_dir: Path, dest_dir: Path, db_path: Path) -> Path:
    cfg = {
        "app": {
            "job": "test-job",
            "ledger_db": f"sqlite:///{db_path.as_posix()}",
            "source": {"transport": "local", "directories": [{"path": str(src_dir)}]},
            "staging": {"transport": "local", "directory": str(staging_dir)},
            "destination": {"transport": "local", "directory": str(dest_dir)},
        }
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


def _make_tree(src_dir: Path) -> None:
    (src_dir / "sub" / "deep").mkdir(parents=True)
    (src_dir / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")
    (src_dir / "sub" / "b.csv").write_text("id,val\n2,def\n", encoding="utf-8")
    (src_dir / "sub" / "deep" / "c.csv").write_text("id,val\n3,ghi\n", encoding="utf-8")


def _success_rows(db_path: Path) -> int:
    repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
    try:
        return len(repo.list_by_status(Status.SUCCESS))
    finally:
        repo.close()


def test_rsa_uploader_directory_source_end_to_end_local(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    _make_tree(src_dir)

    cfg_path = _write_dir_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    # Whole tree copied into the destination, preserving structure.
    # The directory's own name is the batch identity, not a path
    # component: the contents land directly in the destination.
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"
    assert (dest_dir / "sub" / "b.csv").read_text(encoding="utf-8") == "id,val\n2,def\n"
    assert (dest_dir / "sub" / "deep" / "c.csv").read_text(encoding="utf-8") == "id,val\n3,ghi\n"
    # Manifest has exactly one entry: the directory.
    manifests = list((staging_dir / "manifests").glob("*.manifest.json"))
    assert len(manifests) == 1
    manifest = Manifest.from_file(manifests[0])
    assert len(manifest.entries) == 1
    assert manifest.entries[0].name == "inbox"
    assert manifest.entries[0].kind == Kind.DIRECTORY
    assert _success_rows(db_path) == 1


def test_rsa_uploader_directory_dedups_identical_rerun(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    _make_tree(src_dir)

    cfg_path = _write_dir_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"

    # Remove an uploaded file: if the second run re-uploaded, it would come back.
    (dest_dir / "a.csv").unlink()
    assert RSAUploader.main(argv=[]) == 0
    assert not (dest_dir / "a.csv").exists()
    assert _success_rows(db_path) == 1


def test_rsa_uploader_directory_reruns_when_content_changes(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    _make_tree(src_dir)

    cfg_path = _write_dir_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "sub" / "b.csv").read_text(encoding="utf-8") == "id,val\n2,def\n"

    # Same size, new content in a nested file: a new task id, so the run must upload again.
    (src_dir / "sub" / "b.csv").write_text("id,val\n2,deX\n", encoding="utf-8")
    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "sub" / "b.csv").read_text(encoding="utf-8") == "id,val\n2,deX\n"
    assert _success_rows(db_path) == 2


def test_rsa_uploader_directory_reruns_when_file_added(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    _make_tree(src_dir)

    cfg_path = _write_dir_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    (src_dir / "d.csv").write_text("id,val\n4,jkl\n", encoding="utf-8")
    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "d.csv").read_text(encoding="utf-8") == "id,val\n4,jkl\n"
    assert _success_rows(db_path) == 2


def test_rsa_uploader_directory_source_empty_skips(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir(parents=True)

    cfg_path = _write_dir_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    assert not dest_dir.exists()
    assert _success_rows(db_path) == 0


def _write_mixed_config(
    tmp_path: Path,
    src_file: Path,
    src_dir: Path,
    staging_dir: Path,
    dest_dir: Path,
    db_path: Path,
) -> Path:
    cfg = {
        "app": {
            "job": "test-job",
            "ledger_db": f"sqlite:///{db_path.as_posix()}",
            "source": {
                "transport": "local",
                "files": [{"path": str(src_file)}],
                "directories": [{"path": str(src_dir)}],
            },
            "staging": {"transport": "local", "directory": str(staging_dir)},
            "destination": {"transport": "local", "directory": str(dest_dir)},
        }
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


def test_rsa_uploader_mixed_source_end_to_end_local(tmp_path: Path, monkeypatch):
    src_file = tmp_path / "src" / "cover.csv"
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("cover\n", encoding="utf-8")
    _make_tree(src_dir)

    cfg_path = _write_mixed_config(tmp_path, src_file, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    # The single file lands in the destination, and the directory's
    # contents land in the destination too.
    assert (dest_dir / "cover.csv").read_text(encoding="utf-8") == "cover\n"
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"
    assert (dest_dir / "sub" / "b.csv").read_text(encoding="utf-8") == "id,val\n2,def\n"
    # Manifest has two entries: one file, one directory.
    manifests = list((staging_dir / "manifests").glob("*.manifest.json"))
    assert len(manifests) == 1
    manifest = Manifest.from_file(manifests[0])
    assert len(manifest.entries) == 2
    by_kind = {f.name: f.kind for f in manifest.entries}
    assert by_kind == {"cover.csv": Kind.FILE, "inbox": Kind.DIRECTORY}
    assert _success_rows(db_path) == 1


def test_rsa_uploader_mixed_source_dedups_and_reruns(tmp_path: Path, monkeypatch):
    src_file = tmp_path / "src" / "cover.csv"
    src_dir = tmp_path / "src" / "inbox"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("cover\n", encoding="utf-8")
    _make_tree(src_dir)

    cfg_path = _write_mixed_config(tmp_path, src_file, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    (dest_dir / "cover.csv").unlink()
    assert RSAUploader.main(argv=[]) == 0
    assert not (dest_dir / "cover.csv").exists()
    assert _success_rows(db_path) == 1

    # Change only the single file (same size): a new task id.
    src_file.write_text("coveX\n", encoding="utf-8")
    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "cover.csv").read_text(encoding="utf-8") == "coveX\n"
    assert _success_rows(db_path) == 2


def test_rsa_uploader_mixed_source_name_collision(tmp_path: Path, monkeypatch):
    # A file and a directory sharing a top-level name would collide
    # in the flat staging dir: fail loud.
    src_file = tmp_path / "src" / "reports"
    src_dir = tmp_path / "src2" / "reports"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("data\n", encoding="utf-8")
    (src_dir / "sub").mkdir(parents=True)
    (src_dir / "a.csv").write_text("a\n", encoding="utf-8")

    cfg_path = _write_mixed_config(tmp_path, src_file, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    app = RSAUploader(argv=[])
    try:
        with pytest.raises(ValueError, match="share the name"):
            app.run()
    finally:
        app.teardown()


def test_rsa_uploader_optional_directory_skipped(tmp_path: Path, monkeypatch):
    src_file = tmp_path / "src" / "cover.csv"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("cover\n", encoding="utf-8")

    cfg = {
        "app": {
            "job": "test-job",
            "ledger_db": f"sqlite:///{db_path.as_posix()}",
            "source": {
                "transport": "local",
                "files": [{"path": str(src_file)}],
                "directories": [{"path": str(tmp_path / "src" / "missing"), "optional": True}],
            },
            "staging": {"transport": "local", "directory": str(staging_dir)},
            "destination": {"transport": "local", "directory": str(dest_dir)},
        }
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "cover.csv").read_text(encoding="utf-8") == "cover\n"
    manifests = list((staging_dir / "manifests").glob("*.manifest.json"))
    assert len(Manifest.from_file(manifests[0]).entries) == 1
    assert _success_rows(db_path) == 1
