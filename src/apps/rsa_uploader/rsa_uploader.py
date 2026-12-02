import datetime
import shutil
import uuid
from pathlib import Path, PurePosixPath

from apps.rsa_uploader.meta import APP_NAME, VERSION
from libs.fileflow.config import AppConfig
from libs.fileflow.context import Context
from libs.fileflow.entities import Status
from libs.fileflow.manifest import MANIFEST_VERSION, Manifest, ManifestFile
from libs.fileflow.persistence import build_repository
from libs.fileflow.retry import with_retries
from libs.fileflow.transport import Transport, build_transport
from libs.simple_app import SimpleApp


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
        self.LOGGER.info(f"App config loaded: {self.app_config.to_dict()}")

    def extra_args(self, parser):
        parser.add_argument("--action", choices=["dry-run", "full", "upload", "verify", "transfer"])

    def _build_source_transport(self) -> Transport:
        return build_transport(self.source_config)

    def _build_destination_transport(self) -> Transport:
        return build_transport(self.destination_config)

    def _dest_file_path(self, filename: str) -> Path | str:
        if self.destination_config.transport == "local":
            return self.destination_config.resolved_path / filename
        base = str(self.destination_config.resolved_path).replace("\\", "/")
        return (PurePosixPath(base) / filename).as_posix()

    def _download_to_staging(self, task_staging_dir: Path) -> dict[str, int]:
        """Download configured source files into local staging. Returns {filename: source_size}."""
        expected_sizes: dict[str, int] = {}
        with self._build_source_transport() as source_transport:
            for file_cfg in self.source_config.files:
                remote_path = file_cfg.resolved_path
                remote_size = with_retries(lambda p=remote_path: source_transport.size(p))
                if remote_size is None:
                    if file_cfg.optional:
                        self.LOGGER.info(f"Skipping missing optional source file: '{remote_path}'")
                        continue
                    raise FileNotFoundError(f"Required source file not found: {remote_path}")

                local_path = task_staging_dir / remote_path.name
                self.LOGGER.info(f"Downloading '{remote_path}' ({remote_size} bytes) to '{local_path}'")
                with_retries(lambda src=remote_path, dst=local_path: source_transport.download(src, dst))
                expected_sizes[local_path.name] = remote_size
        return expected_sizes

    def _write_and_verify_manifest(
        self,
        task_id: str,
        job: str,
        task_staging_dir: Path,
        expected_sizes: dict[str, int],
    ) -> Manifest:
        """Write manifest to staging and verify it against both staged files and source metadata."""
        manifest = Manifest(version=MANIFEST_VERSION, task_id=task_id, job=job)
        for name in expected_sizes:
            manifest.add_file(ManifestFile.from_file(task_staging_dir / name))

        manifest.write(task_staging_dir)
        problems = manifest.verify(task_staging_dir)

        for entry in manifest.files:
            expected = expected_sizes.get(entry.name)
            if expected is None:
                problems.append(f"unexpected file in manifest: {entry.name}")
            elif entry.size != expected:
                problems.append(
                    f"source size mismatch for {entry.name}: source={expected}, staged={entry.size}"
                )

        if len(manifest.files) != len(expected_sizes):
            problems.append(
                f"manifest file count mismatch: expected {len(expected_sizes)}, got {len(manifest.files)}"
            )

        if problems:
            raise ValueError(f"Manifest verification failed: {'; '.join(problems)}")

        self.LOGGER.info(f"Manifest written and verified for '{job}#{task_id}' ({len(manifest.files)} files)")
        return manifest

    def _upload_to_destination(self, task_staging_dir: Path, manifest: Manifest) -> None:
        """Upload verified staged files to destination and verify uploaded sizes."""
        with self._build_destination_transport() as dest_transport:
            for entry in manifest.files:
                staged_file = task_staging_dir / entry.name
                dest_path = self._dest_file_path(entry.name)
                self.LOGGER.info(f"Uploading '{staged_file}' to '{dest_path}'")
                with_retries(lambda src=staged_file, dst=dest_path: dest_transport.upload(src, dst))

                uploaded_size = with_retries(lambda dst=dest_path: dest_transport.size(dst))
                if uploaded_size is not None and uploaded_size != entry.size:
                    raise ValueError(
                        f"Destination size mismatch for {entry.name}: expected {entry.size}, got {uploaded_size}"
                    )

    def run(self):
        task_id = uuid.uuid4().hex
        job = self.app_config.job
        task_staging_dir = self.staging_config.resolved_path / task_id
        self.LOGGER.info(f"Starting Task: '{job}#{task_id}'")
        try:
            task_staging_dir.mkdir(parents=True, exist_ok=True)

            is_success = self.ledger.claim(task_id=task_id, job=job)
            if is_success:
                self.LOGGER.info(f"Successfully claimed Task: '{job}#{task_id}'")
            else:
                self.LOGGER.error(f"Failed to claim Task: '{job}#{task_id}'")
                return 1

            self.ledger.set_status(task_id=task_id, status=Status.PROCESSING)
            expected_sizes = self._download_to_staging(task_staging_dir)

            if not expected_sizes:
                self.LOGGER.info(f"No files downloaded for Task '{job}#{task_id}'; skipping upload")
                self.ledger.set_status(task_id=task_id, status=Status.SUCCESS, skipped=True)
                shutil.rmtree(task_staging_dir, ignore_errors=True)
                return 0

            manifest = self._write_and_verify_manifest(task_id, job, task_staging_dir, expected_sizes)
            self.ledger.set_status(
                task_id=task_id,
                status=Status.STAGED,
                files=[f.to_dict() for f in manifest.files],
                manifest=str(task_staging_dir / f"{task_id}.manifest.json"),
            )

            self._upload_to_destination(task_staging_dir, manifest)
            self.ledger.set_status(
                task_id=task_id,
                status=Status.SUCCESS,
                destination=str(self.destination_config.resolved_path),
            )
            shutil.rmtree(task_staging_dir, ignore_errors=True)
            self.LOGGER.info(f"Completed Task: '{job}#{task_id}'")
            return 0

        except Exception as e:
            # Keep the staging dir for inspection; never upload a bad file.
            self.LOGGER.error(f"Failed to complete Task '{job}#{task_id}'")
            self.LOGGER.error(e)
            if self.ledger:
                self.ledger.set_status(task_id=task_id, status=Status.FAILED, error=str(e))
            raise

    def teardown(self):
        if getattr(self, "ledger", None) is not None:
            self.ledger.close()
