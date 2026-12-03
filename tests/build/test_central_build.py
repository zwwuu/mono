"""Tests for the central build dispatcher (loaded as a module).

The dispatcher discovers every src/apps/<package>/build.py and
runs each as ``python -m apps.<package>.build`` with PYTHONPATH=src,
so apps.* and libs.* import with no install. A failed app build
fails the whole run (exit 1) instead of being silently skipped.
"""

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("central_build", ROOT / "build.py")
build_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_module)


def test_discover_build_scripts_lists_only_dirs_with_build_py(tmp_path):
    apps = tmp_path / "apps"
    (apps / "alpha").mkdir(parents=True)
    (apps / "alpha" / "build.py").write_text("", encoding="utf-8")
    (apps / "beta_app").mkdir()
    (apps / "beta_app" / "build.py").write_text("", encoding="utf-8")
    (apps / "gamma").mkdir()  # no build.py -> skipped
    (apps / "notes.txt").write_text("", encoding="utf-8")
    found = build_module.discover_build_scripts(apps)
    assert sorted(found) == ["alpha", "beta_app"]
    assert found["alpha"] == (apps / "alpha" / "build.py").resolve()


def test_run_build_invokes_module_with_pythonpath(tmp_path, monkeypatch):
    seen = []

    def fake_run(cmd, check=False, cwd=None, env=None):
        seen.append((cmd, cwd, env))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(build_module.subprocess, "run", fake_run)
    assert build_module.run_build("beta_app") is True
    cmd, cwd, env = seen[0]
    assert cmd == [sys.executable, "-m", "apps.beta_app.build"]
    # cwd=ROOT is where PyInstaller's default dist/build folders land.
    assert cwd == build_module.ROOT
    # PYTHONPATH=src is what lets the per-app module (and PyInstaller)
    # import apps.* and libs.* with no install.
    assert env["PYTHONPATH"].split(os.pathsep)[0] == str(build_module.SRC_DIR)


def test_run_build_returns_false_on_failure(monkeypatch):
    def fake_run(*args, **kwargs):
        raise build_module.subprocess.CalledProcessError(3, ["python"])

    monkeypatch.setattr(build_module.subprocess, "run", fake_run)
    assert build_module.run_build("alpha") is False


def test_main_exits_1_when_an_app_fails(monkeypatch):
    monkeypatch.setattr(
        build_module, "discover_build_scripts", lambda root: {"alpha": None, "beta": None}
    )
    monkeypatch.setattr(sys, "argv", ["build.py"])
    monkeypatch.setattr(
        build_module, "run_build", lambda name: {"alpha": True, "beta": False}[name]
    )
    with pytest.raises(SystemExit, match="1"):
        build_module.main()


def test_main_exits_1_for_unknown_app(monkeypatch):
    monkeypatch.setattr(build_module, "discover_build_scripts", lambda root: {"alpha": None})
    monkeypatch.setattr(sys, "argv", ["build.py", "--app", "nope"])
    with pytest.raises(SystemExit, match="1"):
        build_module.main()


def test_main_no_apps_found_does_not_raise(monkeypatch, capsys):
    monkeypatch.setattr(build_module, "discover_build_scripts", lambda root: {})
    monkeypatch.setattr(sys, "argv", ["build.py"])
    build_module.main()
    assert "No build.py scripts found" in capsys.readouterr().out


def test_build_py_runs_as_script():
    # The __main__ guard: `python build.py --help` must print usage,
    # not silently do nothing.
    import subprocess

    result = subprocess.run(
        [sys.executable, str(ROOT / "build.py"), "--help"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 0
    assert "usage" in result.stdout.lower()


def test_build_py_unknown_app_exits_1():
    import subprocess

    result = subprocess.run(
        [sys.executable, str(ROOT / "build.py"), "--app", "nope"],
        check=False,
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert result.returncode == 1
