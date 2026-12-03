import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC_DIR = ROOT / "src"
APPS_DIR = SRC_DIR / "apps"
DIRS_TO_CLEAN = {
    "build",
    "dist",
    "__pycache__",
}


def remove_directory(path: Path) -> None:
    if path.is_dir():
        print(f"Removing dir: {path} ...")
        shutil.rmtree(path)


def remove_file(path: Path) -> None:
    if path.is_file():
        print(f"Removing file: {path} ...")
        path.unlink()


def clean_build() -> None:
    # Clean top-level directories
    for dir_name in DIRS_TO_CLEAN:
        remove_directory(ROOT / dir_name)
    # Clean matching directories under src
    if SRC_DIR.is_dir():
        for root, dirs, _ in os.walk(SRC_DIR):
            for dir_name in dirs[:]:
                if dir_name in DIRS_TO_CLEAN:
                    full_path = Path(root) / dir_name
                    print(f"Removing dir: {full_path} ...")
                    shutil.rmtree(full_path)
                    dirs.remove(dir_name)
    # Clean spec files
    for spec_file in ROOT.glob("*.spec"):
        remove_file(spec_file.resolve())
    print("Clean complete.\n")


def run_build(name: str) -> bool:
    """Build one app as a module (``python -m apps.<name>.build``),
    with src/ on PYTHONPATH so apps.* and libs.* import with no
    install. Returns True on success, False on failure."""
    print(f"\nBuilding: {name}")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    try:
        subprocess.run(
            [sys.executable, "-m", f"apps.{name}.build"],
            check=True,
            cwd=ROOT,
            env=env,
        )
        print(f"Success: {name}\n")
        return True
    except subprocess.CalledProcessError as exc:
        print(f"Failed: {name} (exit code {exc.returncode})\n")
        return False


def discover_build_scripts(repo_root: Path) -> dict[str, Path]:
    if not repo_root.is_dir():
        return {}
    return {
        app_path.name: (app_path / "build.py").resolve()
        for app_path in sorted(repo_root.iterdir())
        if app_path.is_dir() and (app_path / "build.py").is_file()
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--app", "-a")
    args = parser.parse_args()
    if args.clean:
        clean_build()
    build_scripts = discover_build_scripts(APPS_DIR)
    if not build_scripts:
        print("No build.py scripts found.\n")
    else:
        print(f"Found {len(build_scripts)} build scripts.")
    if args.app:
        print(f"Building '{args.app}' only...")
        if args.app in build_scripts:
            if not run_build(args.app):
                raise SystemExit(1)
        else:
            print(f"Build script not found for {args.app}")
            raise SystemExit(1)
    else:
        for name in build_scripts:
            print(name)
        failed = [name for name in build_scripts if not run_build(name)]
        if failed:
            print(f"Failed: {len(failed)} app(s): {', '.join(failed)}")
            raise SystemExit(1)


if __name__ == "__main__":
    main()
