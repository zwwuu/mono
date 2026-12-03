# Python monorepo

Several apps sharing common libraries, built to executables with
PyInstaller. One install, one dependency set, one build system —
and each app still versions independently, via its own `meta.py`.

## Layout

```text
pyproject.toml            # one distribution: apps.* + libs.*
src/
  apps/
    rsa_uploader/         # an app: __main__.py, rsa_uploader.py, meta.py, build.py
    upload_client/        # standalone upload-test tool (main.py, no build)
  libs/
    build_config/         # the shared PyInstaller build (DefaultBuildConfig)
    fileflow/             # the fileflow library: config, transports, manifest, ledger, retry
    logging/              # the shared static logger (log, setup_logging)
    simple_app/           # bootstrap template for linear apps (SimpleApp)
    sysinfo/              # system, user, and network info
    utils/                # small utilities (exe_dir, retry, deep_merge)
tests/
  build/                  # tests for build.py and build_config.py
  fileflow/               # tests for the fileflow library and rsa_uploader
build.py                  # build all apps, or one: python build.py [--app NAME]
```

The layout rule that makes the build work: **the import path
matches the directory path**. Apps live in `src/apps/<package>/`,
so they are imported as `apps.<package>`; libraries live in
`src/libs/<package>/`, imported as `libs.<package>`. That applies
everywhere, consistently:

- `pyproject.toml` packages: `apps.*` and `libs.*` under `src/`
- app `__main__.py`: absolute import of the app's entry point,
  e.g. `from apps.rsa_uploader.rsa_uploader import RSAUploader`
- tests: `from libs.fileflow.transport import ...`
- per-app `build.py`: `from libs.build_config.build_config
  import DefaultBuildConfig`

## The fileflow library

`libs.fileflow` is the shared core for file-moving apps:

- `config.py` — parses the job config (`AppConfig.from_dict`):
  source, staging, destination, ledger. Unknown keys fail loud.
  Templates in paths (`{client}`, `{year}`) render against a
  `Context`.
- `transport.py` — `Transport` (local, FTP, SFTP) with atomic
  uploads/downloads via a `.part` file + rename, and
  `build_transport(cfg)` to pick one from config.
- `manifest.py` — `Manifest` with `entries` as a list of dicts
  (`{"name", "kind", "size", "sha256"}`): SHA-256 + size per
  file, written to staging and verified before upload.
- `persistence.py` — the ledger (`TaskRepository` on SQLite,
  `NullTaskRepository` when no `ledger_db` is configured) for
  claim/dedup and run status.
- `retry.py` — `with_retries()`: bounded retry with exponential
  backoff for transient (OSError) failures only.

## Apps

**rsa_uploader** (`src/apps/rsa_uploader/`) is the reference app
built on the library: it downloads the configured source files
into staging, seals and verifies a manifest, uploads to the
destination, and records the run in the ledger. It is a
`SimpleApp` subclass, so it gets arg parsing, config loading,
logging, and exit codes from the framework.

Configuration: copy `configs.json` to `config.json` next to the
app (or the exe) and edit it. Paths may use `{year}`, `{month}`,
`{day}` (today's date, filled in automatically) and `{client}`
(passed with `--client NAME`).

```sh
python -m apps.rsa_uploader --client acme
```

**upload_client** (`src/apps/upload_client/main.py`) is a
standalone integration-test tool for a file-upload HTTP API. It
is not a `SimpleApp` and has no build script; run it directly
with its own `config.json`.

## Run from source

```sh
pip install -e .
python -m apps.rsa_uploader --client acme
pytest
```

## Build exes

```sh
python build.py                 # every app
python build.py --app rsa_uploader
```

The root `build.py` discovers every `src/apps/<package>/build.py`
and runs each as `python -m apps.<package>.build` with
`PYTHONPATH=src`, so the `apps.*` and `libs.*` packages import
with no install and no `sys.path` juggling. Each per-app script
is a small `DefaultBuildConfig` subclass (in
`src/libs/build_config/`). A failed app build fails the whole
run (exit 1) instead of being silently skipped.

Each build runs PyInstaller `--onedir`, then copies the app's
`EXTRA_DATAS` flat next to the exe — PyInstaller's `--add-data`
is never used, because it would bury data in `_internal` instead.
The result is `dist/<app>/` plus a zip
`dist/<app>-<version>-<timestamp>.zip`.

If PyInstaller can't resolve a hard import made by the repo's own
code (e.g. a dependency that isn't installed in the build
environment), the build fails loudly naming the modules instead
of shipping an exe that crashes on startup — and the broken
output folder is removed. Third-party optional extras (platform-
specific modules) don't fail the build.

Frozen apps find their config the same way source runs do: the
app's `config.json` sits next to the exe. `config.json`,
`*.db`, and `staging/` are gitignored — never commit a real
config with secrets; `configs.json` is the tracked sample.

## Add a new app

1. Create `src/apps/<package>/` with `__init__.py`,
   `meta.py` (`APP_NAME`, `VERSION`), and `__main__.py`
   (absolute import of the app's entry point).
2. Subclass `libs.simple_app.SimpleApp`: set `APP_NAME`,
   `VERSION`, `CONFIG_FILE` (or leave it `None` for no config),
   add flags in `extra_args(parser)`, implement `run()`.
3. Add `src/apps/<package>/build.py` as a `DefaultBuildConfig`
   subclass that imports `APP_NAME` and `VERSION` from the
   app's `meta.py` (add `EXTRA_DATAS` for data files the exe
   needs next to it):

   ```python
   from apps.<package>.meta import APP_NAME, VERSION
   from libs.build_config.build_config import DefaultBuildConfig


   class MyAppBuild(DefaultBuildConfig):
       APP_NAME = APP_NAME
       VERSION = VERSION


   if __name__ == "__main__":
       MyAppBuild().main()
   ```

4. Add its tests under `tests/<package>/`. Nothing else needs
   editing: the root build discovers apps by scanning
   `src/apps/*/build.py`.

## Versions

The root `pyproject.toml` version (1.0.0) is the distribution
version and is decorative here — nothing is published to PyPI.
The version that matters per app is its own `meta.py`
`VERSION`: the app prints it (`--version`), and the per-app
build script imports it for the zip name. It is never re-declared
as a literal in the build script — only imported.

## Why not uv workspaces / Pants / Bazel?

Python and `pyproject.toml` have no native monorepo concept: one
pyproject equals one distribution. uv workspaces add per-app
pyprojects and one lockfile, and Pants/Bazel add fine-grained
targets and affected-only builds — both are real, and both are
machinery this repo does not yet need. With a handful of small
apps, one owner, and one release rhythm, one pyproject plus the
build above is the simple layout, and per-app independence is
kept where it matters (name, version, entry point, data files).
If apps ever need to be installed or published separately, or
need incompatible dependencies, that is the point to migrate to
uv workspaces.
