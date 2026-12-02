import datetime
import uuid
from pathlib import Path

from apps.rsa_uploader.meta import APP_NAME, VERSION
from libs.fileflow.config import AppConfig
from libs.fileflow.context import Context
from libs.fileflow.entities import Status
from libs.fileflow.persistence import build_repository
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

    def run(self):
        task_id = uuid.uuid4().hex
        job = self.app_config.job
        self.LOGGER.info(f"Starting Task: '{job}#{task_id}'")
        try:
            self.staging_config.resolved_path.mkdir(parents=True, exist_ok=True)

            is_success = self.ledger.claim(task_id=task_id, job=job)
            if is_success:
                self.LOGGER.info(f"Successfully claimed Task: '{job}#{task_id}'")
            else:
                self.LOGGER.error(f"Failed to claimed Task: '{job}#{task_id}'")
                return
        # TODO: download from source to staging, then upload from staging to destination include writing to ledger, proper logging, manifest write to staging, and verify the manifest again the source

        except Exception as e:
            # Keep the staging dir for inspection; never upload a bad file.
            self.LOGGER.error(f"Failed to complete Task '{job}#{task_id}'")
            self.LOGGER.error(e)
            if self.ledger:
                self.ledger.set_status(task_id=task_id, status=Status.FAILED)
            raise
