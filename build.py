import argparse
import os
import shutil
import subprocess
import sys

from pathlib import Path

ROOT = Path('./')
SRC_DIR = Path(ROOT) / "src"
APPS_DIR = Path(SRC_DIR) / "apps"
DIRS_TO_CLEAN = {
    "build",
    "dist",
    "__pycache__",
    "logs",
    "output",
    "downloads",
    "archive",
    "screenshots",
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
    src_path = Path("./src").resolve()
    # Clean top-level directories
    for dir_name in DIRS_TO_CLEAN:
        remove_directory(Path(dir_name).resolve())
    # Clean matching directories under src
    if src_path.is_dir():
        for root, dirs, _ in os.walk(src_path):
            for dir_name in dirs[:]:
                if dir_name in DIRS_TO_CLEAN:
                    full_path = Path(root) / dir_name
                    print(f"Removing dir: {full_path} ...")
                    shutil.rmtree(full_path)
                    dirs.remove(dir_name)
    # Clean spec files
    for spec_file in Path(".").glob("*.spec"):
        remove_file(spec_file.resolve())
    print("Clean complete.\n")


def run_build(script: Path) -> None:
    print(f"\nBuilding: {script.parent}")
    try:
        subprocess.run([sys.executable, str(script)], check=True)
        print(f"Success: {script.parent}\n")
    except subprocess.CalledProcessError as exc:
        print(f"Failed: {script.parent} (exit code {exc.returncode})\n")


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
        script = build_scripts.get(args.app)
        if script:
            print(script)
            run_build(script)
        else:
            print(f"Build script not found for {args.app}")
    else:
        for script in build_scripts.values():
            print(script)
        for script in build_scripts.values():
            run_build(script)
