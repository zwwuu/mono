"""Tests for the round-3 review fixes (context, transport,
manifest, persistence, config, entities)."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from libs.fileflow.config import (
    ConfigError,
    DestinationConfig,
    SourceConfig,
    StagingConfig,
)
from libs.fileflow.context import Context
from libs.fileflow.entities import Status, Task
from libs.fileflow.manifest import MANIFEST_VERSION, Manifest
from libs.fileflow.persistence import TaskRepository
from libs.fileflow.transport import SFTPTransport, TransportKind


def test_resolve_local_path_placeholder_expanding_to_absolute(tmp_path: Path):
    ctx = Context(out_dir=str(tmp_path))
    result = ctx.resolve_local_path(Path("{out_dir}/a.csv"))
    assert result == (tmp_path / "a.csv").resolve()


def test_render_lone_brace_raises_runtime_error():
    with pytest.raises(RuntimeError, match="Bad placeholder"):
        Context().render("a{b.csv")


def test_manifest_from_dict_without_created_at():
    m = Manifest.from_dict({"version": MANIFEST_VERSION, "task_id": "t", "job": "j", "entries": []})
    assert m.created_at


def test_manifest_write_is_atomic(tmp_path: Path):
    m = Manifest(version=MANIFEST_VERSION, task_id="t", job="j")
    m.write(tmp_path)
    assert not list(tmp_path.glob("*.part"))
    assert Manifest.from_file(tmp_path / "t.manifest.json").task_id == "t"


def test_port_must_be_int_in_range():
    base = {"transport": "ftp", "host": "h", "files": []}
    for bad in ("21", 0, 70000, True):
        with pytest.raises(ConfigError, match="port must be"):
            SourceConfig.from_dict({**base, "port": bad})
    assert SourceConfig.from_dict({**base, "port": 21}).port == 21


def test_to_dict_redacts_password():
    cfg = SourceConfig.from_dict(
        {
            "transport": "ftp",
            "host": "h",
            "port": 21,
            "username": "u",
            "password": "secret",
            "files": [],
        }
    )
    assert cfg.to_dict()["password"] == "****"
    assert cfg.password == "secret"


def test_config_transport_must_be_valid_kind():
    # A typo fails loud at config load, naming the valid values.
    with pytest.raises(ConfigError, match="Unknown transport 'ftpp'"):
        SourceConfig.from_dict({"transport": "ftpp", "files": []})
    with pytest.raises(ConfigError, match="Unknown transport 'smb'"):
        DestinationConfig.from_dict({"transport": "smb", "directory": "/tmp/d"})
    with pytest.raises(ConfigError, match="Unknown transport 'ftpp'"):
        StagingConfig.from_dict({"transport": "ftpp", "directory": "/tmp/s"})

    # The member is stored, but to_dict keeps plain strings.
    cfg = SourceConfig.from_dict({"transport": "ftp", "host": "h", "files": []})
    assert cfg.transport is TransportKind.FTP
    assert cfg.to_dict()["transport"] == "ftp"
    assert type(cfg.to_dict()["transport"]) is str
    staging = StagingConfig.from_dict({"directory": "/tmp/s"})
    assert staging.transport is TransportKind.LOCAL
    assert staging.to_dict()["transport"] == "local"


def test_task_to_dict_degrades_on_bad_detail():
    t = Task(task_id="x", job="j", status=Status.INITIAL, detail="not-json")
    assert t.to_dict()["detail"] == {}
    t2 = Task(task_id="x", job="j", status=Status.INITIAL, detail=None)
    assert t2.to_dict()["detail"] == {}


def test_status_is_string_comparable_and_serializes():
    # StrEnum: a member compares equal to its plain string and
    # serializes to JSON as it.
    assert Status.SUCCESS == "SUCCESS"
    assert Status.SUCCESS != "SUCCES"
    t = Task(task_id="x", job="j", status=Status.SUCCESS, detail="{}")
    assert t.to_dict()["status"] == "SUCCESS"
    assert isinstance(t.to_dict()["status"], str)


def test_set_status_rejects_typo_string(tmp_path: Path):
    repo = TaskRepository(f"sqlite:///{tmp_path / 'a.db'}")
    repo.claim(task_id="t-1", job="j")
    with pytest.raises(ValueError, match="is not a valid Status"):
        repo.set_status("t-1", "SUCCES")
    with pytest.raises(ValueError, match="is not a valid Status"):
        repo.set_status("t-1", "success")
    # A valid plain string normalizes to the member.
    repo.set_status("t-1", "SUCCESS")
    assert repo.get("t-1").status == Status.SUCCESS
    repo.close()


def test_sftp_close_closes_both_even_if_first_raises():
    t = SFTPTransport(host="h")
    sftp = MagicMock()
    sftp.close.side_effect = OSError("boom")
    ssh = MagicMock()
    t._sftp = sftp
    t._ssh = ssh
    t.close()  # must not raise
    sftp.close.assert_called_once()
    ssh.close.assert_called_once()


def test_transport_module_does_not_import_paramiko():
    import libs.fileflow.transport as tr

    assert not hasattr(tr, "paramiko")


def test_claim_reraises_non_unique_integrity_error(tmp_path: Path):
    repo = TaskRepository(f"sqlite:///{tmp_path / 'a.db'}")
    try:
        with patch("libs.fileflow.persistence.Session") as mock_session_cls:
            session = MagicMock()
            mock_session_cls.return_value.__enter__.return_value = session
            session.commit.side_effect = IntegrityError(
                "INSERT", {}, Exception("NOT NULL constraint failed: tasks.job")
            )
            with pytest.raises(IntegrityError):
                repo.claim(task_id="x", job="j")
    finally:
        repo.close()
