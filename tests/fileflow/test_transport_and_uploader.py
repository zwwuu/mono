import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apps.rsa_uploader.rsa_uploader import RSAUploader
from libs.fileflow.config import (
    AppConfig,
    ConfigError,
    StagingConfig,
)
from libs.fileflow.entities import Status
from libs.fileflow.manifest import Manifest
from libs.fileflow.persistence import TaskRepository
from libs.fileflow.transport import (
    FTPTransport,
    LocalTransport,
    SFTPTransport,
    TransportKind,
    build_transport,
)


def test_staging_must_be_local():
    with pytest.raises(ConfigError, match="Staging must use 'local' transport"):
        StagingConfig.from_dict({"transport": "ftp", "directory": "./staging"})


def test_build_transport_all_types():
    assert isinstance(build_transport("local"), LocalTransport)
    assert isinstance(
        build_transport("ftp", host="ftp.example.com", port=21, username="u", password="p"),
        FTPTransport,
    )
    assert isinstance(
        build_transport("sftp", host="sftp.example.com", port=22, username="u", password="p"),
        SFTPTransport,
    )

    with pytest.raises(ValueError, match="not a valid TransportKind"):
        build_transport("smb")

    with pytest.raises(ValueError, match="FTP transport requires 'host'"):
        build_transport("ftp", port=21, username="u", password="p")


def test_transport_kind_enum():
    # A plain string becomes the member; a typo fails at construction.
    assert TransportKind("local") is TransportKind.LOCAL
    assert TransportKind("ftp") is TransportKind.FTP
    assert TransportKind("sftp") is TransportKind.SFTP
    assert TransportKind.LOCAL == "local"
    with pytest.raises(ValueError, match="not a valid TransportKind"):
        TransportKind("ftpp")
    with pytest.raises(ValueError, match="not a valid TransportKind"):
        TransportKind("Local")

    # build_transport accepts the member as well as the string.
    assert isinstance(build_transport(TransportKind.LOCAL), LocalTransport)
    assert isinstance(
        build_transport(TransportKind.FTP, host="ftp.example.com", port=21, username="u", password="p"),
        FTPTransport,
    )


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
        patch("paramiko.SSHClient", return_value=mock_ssh),
        SFTPTransport(host="sftp.example.com", port=22, username="u", password="p") as t,
    ):
        assert t.size("/in/file.txt") == 5
        t.download("/in/file.txt", local_file)
        assert local_file.read_bytes() == b"hello"

        t.upload(local_file, "/out/sub/file.txt")
        mock_sftp.put.assert_called_once()
        mock_sftp.posix_rename.assert_called_once_with("/out/sub/file.txt.part", "/out/sub/file.txt")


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
    # Temp task staging dir is cleaned up, but the manifest survives
    # in staging/manifests/ — the ledger's reference must not dangle.
    assert sorted(p.name for p in staging_dir.iterdir()) == ["manifests"]
    manifests = list((staging_dir / "manifests").glob("*.manifest.json"))
    assert len(manifests) == 1
    assert [f.name for f in Manifest.from_file(manifests[0]).entries] == ["a.csv"]
    repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
    try:
        rows = repo.list_by_status(Status.SUCCESS)
        assert len(rows) == 1
        assert rows[0].to_dict()["detail"]["manifest"] == str(manifests[0])
    finally:
        repo.close()


def test_rsa_uploader_status_is_uploading_during_transfer(tmp_path: Path, monkeypatch):
    # STAGED means the manifest is safe; UPLOADING means the transfer
    # is actually in flight. Capture the status at the moment the
    # upload starts.
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    (src_dir / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    seen = {}
    real_upload = RSAUploader._upload_to_destination

    def spy(self, task_staging_dir, manifest):
        repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
        try:
            rows = repo.list_by_status(Status.UPLOADING)
            seen["uploading"] = len(rows)
        finally:
            repo.close()
        return real_upload(self, task_staging_dir, manifest)

    monkeypatch.setattr(RSAUploader, "_upload_to_destination", spy)
    assert RSAUploader.main(argv=[]) == 0
    assert seen["uploading"] == 1
    assert (dest_dir / "a.csv").exists()


def test_rsa_uploader_resumes_after_kill_during_upload(tmp_path: Path, monkeypatch):
    # A kill mid-upload (KeyboardInterrupt bypasses the except
    # handler, so no FAILED is recorded) leaves the row UPLOADING,
    # and the next run completes it instead of skipping or failing.
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    (src_dir / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    state = {"die": True}
    real_upload = RSAUploader._upload_to_destination

    def dying_upload(self, task_staging_dir, manifest):
        if state["die"]:
            raise KeyboardInterrupt
        return real_upload(self, task_staging_dir, manifest)

    monkeypatch.setattr(RSAUploader, "_upload_to_destination", dying_upload)
    # main() catches KeyboardInterrupt and returns 130; the run()
    # except handler only catches Exception, so no FAILED is recorded
    # and the row stays UPLOADING.
    assert RSAUploader.main(argv=[]) == 130

    repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
    try:
        assert len(repo.list_by_status(Status.UPLOADING)) == 1
        assert len(repo.list_by_status(Status.SUCCESS)) == 0
        assert len(repo.list_by_status(Status.FAILED)) == 0
    finally:
        repo.close()

    # Re-run without the kill: the interrupted row resumes and the
    # upload completes under the same task id.
    state["die"] = False
    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"
    repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
    try:
        assert len(repo.list_by_status(Status.SUCCESS)) == 1
        assert len(repo.list_by_status(Status.UPLOADING)) == 0
    finally:
        repo.close()


def test_rsa_uploader_keeps_staging_on_failure(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    # Missing required a.csv -> should fail. There is no manifest yet,
    # so there is no task id and no ledger row, but the scratch staging
    # dir is kept for inspection.

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    app = RSAUploader(argv=[])
    try:
        with pytest.raises(FileNotFoundError):
            app.run()
        assert app.ledger.list_by_status(Status.FAILED) == []
        kept = [p for p in staging_dir.iterdir() if p.is_dir()]
        assert len(kept) == 1
        assert kept[0].name.startswith("tmp-")
    finally:
        app.teardown()


def test_rsa_uploader_dedups_identical_rerun(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    (src_dir / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"

    # Remove the uploaded file: if the second run re-uploaded, it would come back.
    (dest_dir / "a.csv").unlink()
    assert RSAUploader.main(argv=[]) == 0
    assert not (dest_dir / "a.csv").exists()

    # Still exactly one SUCCESS row: the second run claimed the same
    # task id and skipped instead of recording a second task.
    repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
    try:
        assert len(repo.list_by_status(Status.SUCCESS)) == 1
    finally:
        repo.close()


def test_rsa_uploader_reruns_when_content_changes(tmp_path: Path, monkeypatch):
    src_dir = tmp_path / "src"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_dir.mkdir()
    (src_dir / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")

    cfg_path = _write_config(tmp_path, src_dir, staging_dir, dest_dir, db_path)
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n1,abc\n"

    # Same name, new content: a new task id, so the run must upload again.
    (src_dir / "a.csv").write_text("id,val\n2,xyz\n", encoding="utf-8")
    assert RSAUploader.main(argv=[]) == 0
    assert (dest_dir / "a.csv").read_text(encoding="utf-8") == "id,val\n2,xyz\n"

    repo = TaskRepository(f"sqlite:///{db_path.as_posix()}")
    try:
        assert len(repo.list_by_status(Status.SUCCESS)) == 2
    finally:
        repo.close()


def test_rsa_uploader_rejects_basename_collision(tmp_path: Path, monkeypatch):
    src_a = tmp_path / "src_a"
    src_b = tmp_path / "src_b"
    staging_dir = tmp_path / "staging"
    dest_dir = tmp_path / "dest"
    db_path = tmp_path / "agent.db"
    src_a.mkdir()
    src_b.mkdir()
    (src_a / "same.csv").write_text("a\n", encoding="utf-8")
    (src_b / "same.csv").write_text("b\n", encoding="utf-8")

    cfg = {
        "app": {
            "job": "test-job",
            "ledger_db": f"sqlite:///{db_path.as_posix()}",
            "source": {
                "transport": "local",
                "files": [
                    {"path": str(src_a / "same.csv")},
                    {"path": str(src_b / "same.csv")},
                ],
            },
            "staging": {"transport": "local", "directory": str(staging_dir)},
            "destination": {"transport": "local", "directory": str(dest_dir)},
        }
    }
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(RSAUploader, "CONFIG_FILE", cfg_path)

    app = RSAUploader(argv=[])
    try:
        with pytest.raises(ValueError, match="share the name"):
            app.run()
    finally:
        app.teardown()


def test_missing_required_key_raises_config_error():
    with pytest.raises(ConfigError, match="missing required key: 'job'"):
        AppConfig.from_dict(
            {
                "ledger_db": "sqlite:///:memory:",
                "staging": {"directory": "./staging"},
                "source": {"transport": "local", "files": []},
                "destination": {"transport": "local", "directory": "./dest"},
            }
        )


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
