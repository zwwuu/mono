"""Shared libraries for every app in the monorepo.

Subpackages:

- ``libs.build_config`` — the shared PyInstaller build
  (``DefaultBuildConfig``): subclass it per app.
- ``libs.fileflow`` — the fileflow library: job config parsing,
  transports (local/FTP/SFTP), manifest, ledger, retry.
- ``libs.logging`` — the shared static logger (``log``) plus
  ``setup_logging``.
- ``libs.simple_app`` — bootstrap template for linear apps
  (``SimpleApp``): args, config, logging, lifecycle, exit codes.
- ``libs.sysinfo`` — runtime system, user, and network info
  (``system_info``, ``user_info``, ``network_info``,
  ``runtime_info``, ``all_info``).
- ``libs.utils`` — small utilities (``exe_dir``, ``retry``,
  ``deep_merge``).

Import from the subpackage you need, e.g.
``from libs.logging import log, setup_logging``.
"""
