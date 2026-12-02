import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apps.rsa_uploader.rsa_uploader import RSAUploader
from libs.fileflow.config import (
    ConfigError,
    DestinationConfig,
    SourceConfig,
    StagingConfig,
)
from libs.fileflow.context import Context
from libs.fileflow.entities import Status
from libs.fileflow.persistence import TaskRepository
from libs.fileflow.transport import FTPTransport, LocalTransport, SFTPTransport, build_transport


def test_staging_must_be_local():
    with pytest.raises(ConfigError, match="Staging must use 'local' transport"):
        StagingConfig.from_dict({"transport": "ftp", "directory": "./staging"})


def test_build_transport_all_types():
    ctx = Context(year="2026", month="12", day="01")
    local_src = SourceConfig.from_dict({"transport": "local", "files": [{"path": "a.txt"}]}, ctx)
    ftp_src = SourceConfig.from_dict(
        {"transport": "ftp", "host": "ftp.example.com", "files": [{"path": "/in/a.txt"}]}, ctx
    )
    sftp_src = SourceConfig.from_dict(
        {"transport": "sftp", "host": "sftp.example.com", "files": [{"path": "/in/a.txt"}]}, ctx
    )

    assert isinstance(build_transport(local_src), LocalTransport)
    assert isinstance(build_transport(ftp_src), FTPTransport)
    assert isinstance(build_transport(sftp_src), SFTPTransport)

    local_dst = DestinationConfig.from_dict({"transport": "local", "directory": "/tmp/out"}, ctx)
    ftp_dst = DestinationConfig.from_dict(
        {"transport": "ftp", "host": "ftp.example.com", "directory": "/out"}, ctx
    )
    sftp_dst = DestinationConfig.from_dict(
        {"transport": "sftp", "host": "sftp.example.com", "directory": "/out"}, ctx
    )

    assert isinstance(build_transport(local_dst), LocalTransport)
    assert isinstance(build_transport(ftp_dst), FTPTransport)
    assert isinstance(build_transport(sftp_dst), SFTPTransport)


def test_local_transport_roundtrip(tmp_path: Path):
    src = tmp_path / "src.csv"
    src.write_text("col1,col2\n1,2\n", encoding="utf-8")
    staged = tmp_path / "staging" / "src.csv"
    dst = tmp_path / "dest" / "src.csv"

    with LocalTransport() as t:
        assert t.exists(src)
        assert t.size(src) == src.stat().st_size
        assert not t.exists(tmp_path / "missing.csv")

        t.download(src, staged)
        assert staged.read_text(encoding="utf-8") == "col1,col2\n1,2\n"

        t.upload(staged, dst)
        assert dst.read_text(encoding="utf-8") == "col1,col2\n1,2\n"


def test_ftp_transport_download_and_upload(tmp_path: Path):
    mock_ftp = MagicMock()
    mock_ftp.size.return_value = 5
    mock_ftp.pwd.return_value = "/"

    def fake_retrbinary(cmd, callback):
        callback(b"hello")

    mock_ftp.retrbinary.side_effect = fake_retrbinary

    local_file = tmp_path / "staged.txt"
    with (
        patch("libs.fileflow.transport.ftplib.FTP", return_value=mock_ftp),
        FTPTransport(host="ftp.example.com", port=21, username="u", password="p") as t,
    ):
        assert t.size("/in/file.txt") == 5
        t.download("/in/file.txt", local_file)
        assert local_file.read_bytes() == b"hello"

        t.upload(local_file, "/out/sub/file.txt")
        mock_ftp.storbinary.assert_called_once()
        mock_ftp.rename.assert_called_once_with("/out/sub/file.txt.part", "/out/sub/file.txt")


def test_sftp_transport_download_and_upload(tmp_path: Path):
    mock_sftp = MagicMock()
    mock_stat = MagicMock()
    mock_stat.st_size = 5
    mock_sftp.stat.return_value = mock_stat

    def fake_get(remote, local):
        Path(local).write_bytes(b"hello")

    mock_sftp.get.side_effect = fake_get

    mock_ssh = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp

    local_file = tmp_path / "staged.txt"
    with (
        patch("libs.fileflow.transport.paramiko.SSHClient", return_value=mock_ssh),
        SFTPTransport(host="sftp.example.com", port=22, username="u", password="p") as t,
    ):
        assert t.size("/in/file.txt") == 5
        t.download("/in/file.txt", local_file)
        assert local_file.read_bytes() == b"hello"

        t.upload(local_file, "/out/sub/file.txt")
        mock_sftp.put.assert_called_once()
        mock_sftp.posix_rename.assert_called_once_with(
            "/out/sub/file.txt.part", "/out/sub/file.txt"
        )


def _write_config(tmp_path: Path, src_dir: Path, staging_dir: Path, dest_dir: Path, db_path: Path) -> Path:
    cfg = {
        "app": {
            "job": "test-job",
            "ledger_db": f"sqlite:///{db_path.as_posix()}",
            "source": {
                "transport": "local",
                "files": [
                    {"path": str(src_dir / "a.csv")},
                    {"path": str(src_dir / "optional.csv"), "optional": True},
                ],
            },
            "staging": {
                "transport": "local",
                "directory": str(staging_dir),
            },
            "destination": {
                "transport": "local",
                "directory": str(dest_dir),
            },
        }
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg_path


def test_rsa_uploader_end_to_end_local(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    (src_dir / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    exit_code = RSAUploader.main(argv=[])
    assert exit_code == 0
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"
    assert not (dest_dir / "optional.csv").exists()
    # Temp staging dir should be cleaned up after success
    assert list(staging_dir.iterdir()) == []


def test_rsa_uploader_keeps_staging_on_failure(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    # Missing required a.csv -> should fail and record FAILED in ledger

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    app = RSAUploader(argv=[])
    try:
        with pytest.raises(FileNotFoundError):
            app.run()
        failed_tasks = app.ledger.list_by_status(Status.FAILED)
        assert len(failed_tasks) == 1
        task_dir = staging_dir / failed_tasks[0].task_id
        assert task_dir.is_dir()
    finally:
        app.teardown()


def test_task_repository_autoincrement_id_and_unique_task_id(tmp_path: Path):
    repo = TaskRepository(f"sqlite:///{(tmp_path / 'ledger.db').as_posix()}")
    try:
        assert repo.claim(task_id="t-1", job="job-a") is True
        assert repo.claim(task_id="t-1", job="job-a") is False
        assert repo.claim(task_id="t-2", job="job-a") is True

        repo.set_status("t-1", Status.SUCCESS, count=3)
        t1 = repo.get("t-1")
        t2 = repo.get("t-2")
        assert t1 is not None and t2 is not None
        assert t1.id == 1
        assert t2.id == 2
        assert t1.status == Status.SUCCESS
        assert t1.to_dict()["id"] == 1
    finally:
        repo.close()
