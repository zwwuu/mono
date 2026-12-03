import datetime
import hashlib
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from apps.rsa_uploader.meta import APP_NAME, VERSION
from libs.fileflow.config import AppConfig
from libs.fileflow.context import Context
from libs.fileflow.entities import Status
from libs.fileflow.manifest import MANIFEST_VERSION, Kind, Manifest, ManifestEntry
from libs.fileflow.persistence import build_repository
from libs.fileflow.transport import Transport, TransportKind, build_transport
from libs.simple_app import SimpleApp


@dataclass
class _StagedBatch:
    """What _download_to_staging put in the scratch dir.

    `names` are the top-level staged names (file basenames and
    directory names); `expected_sizes` their source sizes (per file,
    or total tree size per directory); `directories` is the subset
    of `names` that are directories. `file_count` is the number of
    files actually downloaded (0 means nothing to do)."""

    names: list[str]
    expected_sizes: dict[str, int]
    directories: set[str] = field(default_factory=set)
    file_count: int = 0


class RSAUploader(SimpleApp):
    APP_NAME: str = APP_NAME
    VERSION: str = VERSION
    CONFIG_FILE: Path = Path("./config.json")

    def __init__(self, argv=None):
        super().__init__(argv)
        today = datetime.date.today()
        self.context = Context(year=f"{today.year:04d}", month=f"{today.month:02d}", day=f"{today.day:02d}")
        self.LOGGER.info(f"Context loaded: {self.context.to_dict()}")
        self.app_config = AppConfig.from_dict(self.CONFIGS["app"], self.context)
        self.source_config = self.app_config.source
        self.staging_config = self.app_config.staging
        self.destination_config = self.app_config.destination
        self.ledger = build_repository(self.app_config.ledger_db)
        self.LOGGER.info(f"App config loaded: job={self.app_config.job}: {self.app_config.to_dict()}")

    def extra_args(self, parser):
        parser.add_argument("--action", choices=["dry-run", "full", "upload", "verify", "transfer"])

    def _build_source_transport(self) -> Transport:
        cfg = self.source_config
        return build_transport(
            cfg.transport,
            host=cfg.host,
            port=cfg.port,
            username=cfg.username,
            password=cfg.password,
        )

    def _build_destination_transport(self) -> Transport:
        cfg = self.destination_config
        return build_transport(
            cfg.transport,
            host=cfg.host,
            port=cfg.port,
            username=cfg.username,
            password=cfg.password,
        )

    def _dest_file_path(self, filename: str) -> str:
        if self.destination_config.transport == TransportKind.LOCAL:
            return str(self.destination_config.resolved_path / filename)
        base = str(self.destination_config.resolved_path).replace("\\", "/")
        return (PurePosixPath(base) / filename).as_posix()

    def _download_to_staging(self, task_staging_dir: Path) -> _StagedBatch:
        """Download the source into local staging.

        Files land flat in staging; each directory lands as a tree
        under staging/<dirname>/, preserving relative paths. The
        top-level staged names must be unique across both -- a file
        and a directory sharing a name would overwrite each other.
        """
        names: list[str] = []
        expected_sizes: dict[str, int] = {}
        directories: set[str] = set()
        file_count = 0
        seen: set[str] = set()
        with self._build_source_transport() as source_transport:
            for file_cfg in self.source_config.files:
                remote_path = file_cfg.resolved_path
                remote_size = source_transport.size(remote_path)
                if remote_size is None:
                    if file_cfg.optional:
                        self.LOGGER.info(f"Skipping missing optional source file: '{remote_path}'")
                        continue
                    raise FileNotFoundError(f"Required source file not found: {remote_path}")

                if remote_path.name in seen:
                    raise ValueError(
                        f"Two source entries share the name '{remote_path.name}': "
                        f"'{remote_path}' collides with an earlier entry"
                    )
                seen.add(remote_path.name)
                local_path = task_staging_dir / remote_path.name
                self.LOGGER.info(f"Downloading '{remote_path}' ({remote_size} bytes) to '{local_path}'")
                source_transport.download(remote_path, local_path)
                expected_sizes[local_path.name] = remote_size
                names.append(local_path.name)
                file_count += 1

            for dir_cfg in self.source_config.directories:
                remote_dir = dir_cfg.resolved_path
                if not source_transport.is_dir(remote_dir):
                    if dir_cfg.optional:
                        self.LOGGER.info(f"Skipping missing optional source directory: '{remote_dir}'")
                        continue
                    raise FileNotFoundError(f"Required source directory not found: {remote_dir}")

                dirname = remote_dir.name
                if dirname in seen:
                    raise ValueError(
                        f"Two source entries share the name '{dirname}': '{remote_dir}' collides with an earlier entry"
                    )
                seen.add(dirname)
                total_source_size = 0
                downloaded = 0
                relpaths = source_transport.list_tree(remote_dir)
                for rel in relpaths:
                    remote_path = f"{remote_dir}/{rel}"
                    remote_size = source_transport.size(remote_path)
                    if remote_size is None:
                        # Listed a moment ago, gone now: skip it. The
                        # manifest is built from what actually landed in
                        # staging, so a vanished file is simply absent.
                        self.LOGGER.info(f"Skipping source file that vanished: '{remote_path}'")
                        continue
                    local_path = task_staging_dir / dirname / rel
                    self.LOGGER.info(f"Downloading '{remote_path}' ({remote_size} bytes) to '{local_path}'")
                    source_transport.download(remote_path, local_path)
                    total_source_size += remote_size
                    downloaded += 1
                expected_sizes[dirname] = total_source_size
                names.append(dirname)
                directories.add(dirname)
                file_count += downloaded

        return _StagedBatch(
            names=names,
            expected_sizes=expected_sizes,
            directories=directories,
            file_count=file_count,
        )

    def _write_and_verify_manifest(self, job: str, task_staging_dir: Path, batch: _StagedBatch) -> Manifest:
        """Write manifest to staging and verify it against both staged files and source metadata.

        The manifest's task_id is derived from the work itself -- the
        job plus the exact contents -- so identical work re-runs
        under the same id and the ledger claim dedups it, while
        changed content is a new id, i.e. new work. A directory is
        a single entry whose sha256 is the tree fingerprint.
        """
        entries = []
        for name in batch.names:
            path = task_staging_dir / name
            if name in batch.directories:
                entries.append(ManifestEntry.from_dir(path))
            else:
                entries.append(ManifestEntry.from_file(path))
        fingerprint = "|".join(f"{f.kind}:{f.name}:{f.sha256}" for f in sorted(entries, key=lambda f: f.name))
        task_id = hashlib.sha256(f"{job}|{fingerprint}".encode()).hexdigest()

        manifest = Manifest(version=MANIFEST_VERSION, task_id=task_id, job=job)
        for entry in entries:
            manifest.add_entry(entry)

        manifest.write(task_staging_dir)
        problems = manifest.verify(task_staging_dir)

        for entry in manifest.entries:
            expected = batch.expected_sizes.get(entry.name)
            if expected is None:
                problems.append(f"unexpected entry in manifest: {entry.name}")
            elif entry.size != expected:
                problems.append(f"source size mismatch for {entry.name}: source={expected}, staged={entry.size}")

        if len(manifest.entries) != len(batch.names):
            problems.append(f"manifest entry count mismatch: expected {len(batch.names)}, got {len(manifest.entries)}")

        if problems:
            raise ValueError(f"Manifest verification failed: {'; '.join(problems)}")

        self.LOGGER.info(f"Manifest written and verified for '{job}#{task_id}' ({len(manifest.entries)} entries)")
        return manifest

    def _persist_manifest(self, task_staging_dir: Path, task_id: str) -> Path:
        """Copy the verified manifest out of the per-task staging dir
        (deleted on success) into <staging>/manifests/, so the path
        recorded in the ledger keeps pointing at a real file."""
        manifests_dir = self.staging_config.resolved_path / "manifests"
        manifests_dir.mkdir(parents=True, exist_ok=True)
        src = task_staging_dir / f"{task_id}.manifest.json"
        dst = manifests_dir / f"{task_id}.manifest.json"
        shutil.copy2(src, dst)
        return dst

    def _upload_to_destination(self, task_staging_dir: Path, manifest: Manifest) -> None:
        """Upload verified staged files to destination and verify uploaded sizes."""
        with self._build_destination_transport() as dest_transport:
            for entry in manifest.entries:
                if entry.kind == Kind.DIRECTORY:
                    self._upload_directory(dest_transport, task_staging_dir / entry.name)
                else:
                    staged_file = task_staging_dir / entry.name
                    dest_path = self._dest_file_path(entry.name)
                    self._upload_one(dest_transport, staged_file, dest_path, entry.size)

    def _upload_one(self, dest_transport: Transport, staged_file: Path, dest_path: str, expected_size: int) -> None:
        self.LOGGER.info(f"Uploading '{staged_file}' to '{dest_path}'")
        dest_transport.upload(staged_file, dest_path)
        uploaded_size = dest_transport.size(dest_path)
        if uploaded_size is not None and uploaded_size != expected_size:
            raise ValueError(
                f"Destination size mismatch for {dest_path}: expected {expected_size}, got {uploaded_size}"
            )

    def _upload_directory(self, dest_transport: Transport, staged_dir: Path) -> None:
        """Upload a staged directory tree into the destination directory,
        preserving relative paths. The directory's own name is the batch
        identity (the manifest entry), not part of the destination path --
        the contents land directly in the destination, as files do."""
        staged_files = sorted(p.relative_to(staged_dir).as_posix() for p in staged_dir.rglob("*") if p.is_file())
        for rel in staged_files:
            staged_file = staged_dir / rel
            dest_path = self._dest_file_path(rel)
            self._upload_one(dest_transport, staged_file, dest_path, staged_file.stat().st_size)

    def run(self):
        job = self.app_config.job
        # The task id is derived from the manifest, which doesn't exist
        # until after the download, so stage into a scratch dir; the id
        # lives in the ledger and the manifest, not the dir name.
        scratch_dir = self.staging_config.resolved_path / f"tmp-{uuid.uuid4().hex}"
        task_id: str | None = None
        self.LOGGER.info(f"Starting job: '{job}'")
        try:
            scratch_dir.mkdir(parents=True, exist_ok=True)

            batch = self._download_to_staging(scratch_dir)

            if batch.file_count == 0:
                self.LOGGER.info(f"No files downloaded for job '{job}'; skipping upload")
                shutil.rmtree(scratch_dir, ignore_errors=True)
                return 0

            manifest = self._write_and_verify_manifest(job, scratch_dir, batch)
            task_id = manifest.task_id
            self.LOGGER.info(f"Starting Task: '{job}#{task_id}'")

            # The claim dedups identical work: the id is the content,
            # so a re-run of the same files collides here by design.
            if not self.ledger.claim(task_id=task_id, job=job):
                existing = self.ledger.get(task_id)
                if existing is not None and existing.status == Status.SUCCESS:
                    self.LOGGER.info(f"Task '{job}#{task_id}' already uploaded; skipping")
                    shutil.rmtree(scratch_dir, ignore_errors=True)
                    return 0
                # Not SUCCESS: the previous attempt never finished, so
                # carry on and complete it (re-uploading the same files
                # is harmless -- atomic .part + rename, same content).
                self.LOGGER.info(f"Task '{job}#{task_id}' was started but not completed; continuing")
            else:
                self.LOGGER.info(f"Successfully claimed Task: '{job}#{task_id}'")

            self.ledger.set_status(task_id=task_id, status=Status.PROCESSING)
            manifest_path = self._persist_manifest(scratch_dir, task_id)
            self.ledger.set_status(
                task_id=task_id,
                status=Status.STAGED,
                entries=[e.to_dict() for e in manifest.entries],
                manifest=str(manifest_path),
            )

            # STAGED means the manifest is safe; UPLOADING means the
            # transfer is actually in flight, so a row stuck in
            # STAGED never started uploading and a row stuck in
            # UPLOADING died mid-transfer. Both resume on re-run.
            self.ledger.set_status(task_id=task_id, status=Status.UPLOADING)
            self._upload_to_destination(scratch_dir, manifest)
            self.ledger.set_status(
                task_id=task_id, status=Status.SUCCESS, destination=str(self.destination_config.resolved_path)
            )
            shutil.rmtree(scratch_dir, ignore_errors=True)
            self.LOGGER.info(f"Completed Task: '{job}#{task_id}'")
            return 0

        except Exception as e:
            # Keep the staging dir for inspection; never upload a bad file.
            # No logging here: SimpleApp.main() logs the unhandled error.
            # task_id is None before the manifest exists, so there is no
            # ledger row to mark FAILED yet.
            if self.ledger and task_id is not None:
                self.ledger.set_status(task_id=task_id, status=Status.FAILED, error=str(e))
            raise

    def teardown(self):
        if getattr(self, "ledger", None) is not None:
            self.ledger.close()
