"""Tests for the manifest: round-trip, verification, and the
created_at default (a bound method of one import-time datetime
would stamp every manifest with the same time)."""

import shutil
import time
from pathlib import Path

import pytest

from libs.fileflow.manifest import MANIFEST_VERSION, Kind, Manifest, ManifestEntry


def _manifest(tmp_path: Path) -> tuple[Manifest, Path]:
    base = tmp_path / "staging"
    base.mkdir()
    (base / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")
    (base / "b.csv").write_text("id,val\n2,def\n", encoding="utf-8")
    manifest = Manifest(version=MANIFEST_VERSION, task_id="t-1", job="test-job")
    manifest.add_entry(ManifestEntry.from_file(base / "a.csv"))
    manifest.add_entry(ManifestEntry.from_file(base / "b.csv"))
    return manifest, base


def test_round_trip(tmp_path: Path):
    manifest, base = _manifest(tmp_path)
    manifest.write(base)
    loaded = Manifest.from_file(base / "t-1.manifest.json")
    assert loaded == manifest
    assert loaded.verify(base) == []


def test_created_at_is_fresh_per_manifest():
    first = Manifest(version=MANIFEST_VERSION, task_id="t-1", job="j")
    time.sleep(0.01)
    second = Manifest(version=MANIFEST_VERSION, task_id="t-2", job="j")
    assert first.created_at != second.created_at


def test_add_entry_replaces_same_name(tmp_path: Path):
    manifest, base = _manifest(tmp_path)
    (base / "a.csv").write_text("changed\n", encoding="utf-8")
    manifest.add_entry(ManifestEntry.from_file(base / "a.csv"))
    assert [f.name for f in manifest.entries] == ["a.csv", "b.csv"]
    assert manifest.entries[0].size == len("changed\n")
    assert manifest.verify(base) == []


def test_verify_catches_problems(tmp_path: Path):
    manifest, base = _manifest(tmp_path)
    assert manifest.verify(base) == []

    (base / "a.csv").write_text("tampered\n", encoding="utf-8")
    problems = manifest.verify(base)
    assert any("size mismatch" in p or "sha256 mismatch" in p for p in problems)

    (base / "b.csv").unlink()
    problems = manifest.verify(base)
    assert any("missing file: b.csv" in p for p in problems)


def test_verify_rejects_wrong_version_and_empty(tmp_path: Path):
    manifest, base = _manifest(tmp_path)
    manifest.version = 99
    assert manifest.verify(base) == ["unsupported manifest version: 99"]

    empty = Manifest(version=MANIFEST_VERSION, task_id="t-2", job="j")
    assert empty.verify(base) == ["manifest lists no entries"]


def test_verify_rejects_path_escape(tmp_path: Path):
    manifest, base = _manifest(tmp_path)
    manifest.entries.append(ManifestEntry(kind=Kind.FILE, name="../escape.csv", size=1, sha256="0" * 64))
    problems = manifest.verify(base)
    assert any("path escapes base_dir" in p for p in problems)


def test_from_file_missing_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        ManifestEntry.from_file(tmp_path / "nope.csv")


def _tree(tmp_path: Path) -> Path:
    base = tmp_path / "inbox"
    (base / "sub").mkdir(parents=True)
    (base / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")
    (base / "sub" / "b.csv").write_text("id,val\n2,def\n", encoding="utf-8")
    return base


def test_from_dir_tree_fingerprint(tmp_path: Path):
    base = _tree(tmp_path)
    entry = ManifestEntry.from_dir(base)
    assert entry.kind == Kind.DIRECTORY
    assert entry.name == "inbox"
    assert entry.size == len("id,val\n1,abc\n") + len("id,val\n2,def\n")
    assert len(entry.sha256) == 64
    # Deterministic: the same tree hashes to the same fingerprint.
    assert ManifestEntry.from_dir(base).sha256 == entry.sha256


def test_kind_typo_fails_at_construction():
    # A typo'd kind is a ValueError at the call site, not a silent
    # bad kind that only verify() would catch.
    with pytest.raises(ValueError, match="is not a valid Kind"):
        ManifestEntry(kind="flie", name="a.csv", size=1, sha256="0" * 64)
    with pytest.raises(ValueError, match="is not a valid Kind"):
        ManifestEntry(kind="dir", name="a.csv", size=1, sha256="0" * 64)


def test_kind_bad_value_in_dict_fails():
    with pytest.raises(ValueError, match="is not a valid Kind"):
        ManifestEntry.from_dict({"kind": "Directory", "name": "a.csv", "size": 1, "sha256": "0" * 64})


def test_kind_serializes_as_plain_string(tmp_path: Path):
    # The manifest JSON carries the plain string, so the on-disk
    # format is unchanged by the enum.
    manifest, base = _manifest(tmp_path)
    sub = base / "sub"
    sub.mkdir()
    (sub / "c.csv").write_text("id,val\n3,ghi\n", encoding="utf-8")
    manifest.add_entry(ManifestEntry.from_dir(sub))
    data = manifest.to_dict()
    assert [e["kind"] for e in data["entries"]] == ["file", "file", "directory"]
    assert all(isinstance(e["kind"], str) for e in data["entries"])
    restored = Manifest.from_dict(data)
    assert [e.kind for e in restored.entries] == [Kind.FILE, Kind.FILE, Kind.DIRECTORY]


def test_from_dir_fingerprint_detects_changes(tmp_path: Path):
    base = _tree(tmp_path)
    original = ManifestEntry.from_dir(base).sha256

    # Same-size content change: the fingerprint must change -- it is
    # content-derived, not size-derived.
    (base / "a.csv").write_text("id,val\n1,abX\n", encoding="utf-8")
    assert ManifestEntry.from_dir(base).sha256 != original

    # Restore, then rename: also a new fingerprint.
    (base / "a.csv").write_text("id,val\n1,abc\n", encoding="utf-8")
    assert ManifestEntry.from_dir(base).sha256 == original
    (base / "a.csv").rename(base / "a2.csv")
    assert ManifestEntry.from_dir(base).sha256 != original

    # And an added file.
    (base / "c.csv").write_text("new\n", encoding="utf-8")
    assert ManifestEntry.from_dir(base).sha256 != original


def test_manifest_verify_dir_entry(tmp_path: Path):
    base = _tree(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    # Stage the tree under staging/<dirname>/, as the uploader does.
    shutil.copytree(base, staging / "inbox")
    manifest = Manifest(version=MANIFEST_VERSION, task_id="t-1", job="test-job")
    manifest.add_entry(ManifestEntry.from_dir(staging / "inbox"))
    assert manifest.verify(staging) == []

    # Tamper with a file deep in the tree, same size: the single dir
    # entry must catch it via the tree fingerprint.
    (staging / "inbox" / "sub" / "b.csv").write_text("id,val\n2,deX\n", encoding="utf-8")
    problems = manifest.verify(staging)
    assert any("sha256 mismatch" in p for p in problems)

    # A different size is caught by the size check instead.
    (staging / "inbox" / "sub" / "b.csv").write_text("tampered\n", encoding="utf-8")
    problems = manifest.verify(staging)
    assert any("size mismatch" in p for p in problems)

    # Remove the directory entirely.
    shutil.rmtree(staging / "inbox")
    problems = manifest.verify(staging)
    assert any("missing directory: inbox" in p for p in problems)


def test_from_dir_missing_raises(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        ManifestEntry.from_dir(tmp_path / "nope")
