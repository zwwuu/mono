import argparse
import json
from abc import ABC, abstractmethod
from logging import Logger
from pathlib import Path

from libs.logging import log, setup_logging
from libs.utils import exe_dir


class SimpleApp(ABC):
    # -- identity: declared by each app's subclass (required) --
    APP_NAME: str
    VERSION: str
    CONFIG_FILE: Path | None = None
    CONFIGS: dict = {}
    LOGGER: Logger | None = None

    def __init__(self, argv=None):
        """
        argv: CLI args (None = sys.argv).
        """
        if not self.APP_NAME:
            raise TypeError(f"{type(self).__name__} must set APP_NAME")

        if not self.VERSION:
            raise TypeError(f"{type(self).__name__} must set VERSION")

        parser = argparse.ArgumentParser(prog=self.APP_NAME)
        parser.add_argument("--version", action="version", version=f"{self.APP_NAME}-{self.VERSION}")
        self.extra_args(parser)
        self.args: argparse.Namespace = parser.parse_args(argv)

        setup_logging()
        self.LOGGER = log

        if self.CONFIG_FILE:
            if not Path(self.CONFIG_FILE).is_absolute():
                self.CONFIG_FILE = Path(exe_dir()) / self.CONFIG_FILE

            if self.CONFIG_FILE.is_file():
                with open(self.CONFIG_FILE, "r", encoding="utf-8") as f:
                    self.CONFIGS = json.load(f)

    # -- customization points: override in the subclass --
    def extra_args(self, parser):
        """Add app-specific CLI flags. Default: none."""

    # -- lifecycle: the framework calls these in order --
    def setup(self):
        """Optional hook: runs before run()."""

    @abstractmethod
    def run(self):
        """The app's logic. Subclasses must implement this."""

    def teardown(self):
        """Optional hook: always runs after run(), even on error."""

    @classmethod
    def main(cls, argv=None):
        """Entry point: bootstrap, then setup() -> run() -> teardown().

        Returns the exit code: run()'s return value, 0 when run() returns None, 130 on Ctrl-C, 1 on unhandled error
        """
        try:
            app = cls(argv=argv)
        except Exception:  # startup catch-all maps any failure to exit 1
            return 1

        try:
            app.setup()
            exit_code = app.run()
            return 0 if exit_code is None else exit_code
        except KeyboardInterrupt:
            app.LOGGER.warning("interrupted by user")
            return 130
        except Exception as e:
            app.LOGGER.exception("unhandled error")
            app.LOGGER.exception(e)
            return 1
        finally:
            try:
                app.teardown()
            except Exception as e:
                app.LOGGER.exception("teardown failed")
                app.LOGGER.exception(e)
