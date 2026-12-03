from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

MANIFEST_VERSION = 1


def file_fingerprint(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dir_fingerprint(directory: Path) -> tuple[str, int]:
    """(sha256, total bytes) of a directory tree"""
    hasher = hashlib.sha256()
    total = 0
    files = sorted(
        (p for p in directory.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(directory).as_posix(),
    )
    for path in files:
        rel = path.relative_to(directory).as_posix()
        hasher.update(f"{rel}:{file_fingerprint(path)}\n".encode())
        total += path.stat().st_size
    return hasher.hexdigest(), total


@dataclass
class ManifestEntry:
    kind: str
    name: str
    size: int
    sha256: str

    @classmethod
    def from_file(cls, path: Path) -> ManifestEntry:
        if not path.is_file():
            raise FileNotFoundError(f"File not found or not a regular file: {path}")

        return cls(
            kind="file",
            name=path.name,
            size=path.stat().st_size,
            sha256=file_fingerprint(path),
        )

    @classmethod
    def from_dir(cls, path: Path) -> ManifestEntry:
        """One entry for a whole directory: its sha256 is the tree
        fingerprint, its size the total bytes of the files in it."""
        if not path.is_dir():
            raise FileNotFoundError(f"Directory not found: {path}")

        dir_sha, total = dir_fingerprint(path)
        return cls(
            kind="directory",
            name=path.name,
            size=total,
            sha256=dir_sha,
        )

    @classmethod
    def from_dict(cls, data: dict) -> ManifestEntry:
        kind = data["kind"]
        if kind == "file":
            return cls.from_file(data["path"])

        if kind == "directory":
            return cls.from_dir(data["path"])

        raise Exception(f"Unknown manifest entry kind: {kind}")

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "name": self.name,
            "size": self.size,
            "sha256": self.sha256,
        }


@dataclass
class Manifest:
    version: int
    task_id: str
    job: str
    entries: list[ManifestEntry] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict:
        return {
            "version": self.version,
            "task_id": self.task_id,
            "job": self.job,
            "created_at": self.created_at,
            "entries": [dict(e) for e in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Manifest:
        return cls(
            version=data["version"],
            task_id=data["task_id"],
            job=data["job"],
            entries=[ManifestEntry.from_dict(e) for e in data["entries"]],
            created_at=data["created_at"]
        )

    @classmethod
    def from_file(cls, path: Path) -> Manifest:
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def write(self, directory: Path) -> None:
        # Atomic: write to a .part file, then rename, so a concurrent
        # reader never sees a half-written manifest.
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.task_id}.manifest.json"
        tmp = path.with_name(path.name + ".part")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f)
        tmp.replace(path)

    def add_entry(self, entry: ManifestEntry) -> None:
        # Names are unique in a manifest (verify() rejects duplicates),
        # so re-adding a name replaces the earlier entry.
        for i, existing in enumerate(self.entries):
            if existing.name == entry.name and existing.kind == entry.kind:
                self.entries[i] = entry
                return
        self.entries.append(entry)

    def verify(self, base_dir: Path) -> list[str]:
        if self.version != MANIFEST_VERSION:
            return [f"unsupported manifest version: {self.version}"]

        problems: list[str] = []
        if len(self.entries) == 0:
            problems.append("manifest lists no entries")
            return problems

        base = base_dir.resolve()
        seen: set[str] = set()

        for entry in self.entries:
            name = entry.name
            if name in seen:
                problems.append(f"duplicate entry: {name}")
                continue
            seen.add(name)

            if entry.kind != "file" and entry.kind != "directory":
                problems.append(f"unknown entry kind: {entry.kind} for {name}")
                continue

            target = (base / name).resolve()
            if not target.is_relative_to(base):
                problems.append(f"path escapes base_dir: {name}")
                continue

            if entry.kind == "directory":
                if not target.is_dir():
                    problems.append(f"missing directory: {name}")
                    continue

                dir_sha, total = dir_fingerprint(target)
                if entry.size != total:
                    problems.append(f"size mismatch: {name} expected {entry.size}, got {total}")
                    continue

                if entry.sha256 != dir_sha:
                    problems.append(f"sha256 mismatch: {name} expected {entry.sha256}, got {dir_sha}")
                    continue

            if entry.kind == "file":
                file = target
                if not file.is_file():
                    problems.append(f"missing file: {name}")
                    continue

                file_size = file.stat().st_size
                if entry.size != file_size:
                    problems.append(f"size mismatch: {name} expected {entry.size}, got {file_size}")
                    continue

                file_sha256 = file_fingerprint(file)
                if entry.sha256 != file_sha256:
                    problems.append(f"sha256 mismatch: {name} expected {entry.sha256}, got {file_sha256}")

        return problems
