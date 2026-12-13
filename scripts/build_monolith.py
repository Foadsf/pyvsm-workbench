#!/usr/bin/env python3
"""Build a single-file monolithic portable executable for pyvsm-workbench on the host OS/arch.

Bundles a relocatable standalone Python 3.12 runtime (via uv python-build-standalone),
PySide6-Essentials, numpy, pyqtgraph, pygdbmi, the PyVSM MVP package, and the pyvsm-workbench
launcher + historical prototype inside a native Go single-file executable.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.12"
DEFAULT_VERSION = "0.1.1"
DEFAULT_PYVSM_URL = "git+https://github.com/Foadsf/pyvsm.git@v0.1.1"


def host_target() -> tuple[str, str, str]:
    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    is_arm64 = machine in ("arm64", "aarch64")
    if sys_name == "windows":
        return "windows", ("arm64" if is_arm64 else "x64"), ".exe"
    if sys_name == "darwin":
        return "macos", ("arm64" if is_arm64 else "x64"), ""
    return "linux", ("aarch64" if is_arm64 else "x86_64"), ""


def remove_readonly(func, path, _exc_info) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def rmtree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onerror=remove_readonly)


def find_uv() -> str:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is required to fetch the relocatable standalone Python runtime")
    return uv


def find_go() -> str:
    go = shutil.which("go")
    if not go:
        raise SystemExit("Go 1.21+ is required to compile the monolithic executable")
    return go


def resolve_pyvsm_source(explicit: str | None) -> str:
    if explicit:
        return explicit
    sibling = ROOT.parent / "pyvsm"
    if (sibling / "pyproject.toml").is_file() and (sibling / "pyvsm" / "__main__.py").is_file():
        return str(sibling)
    return DEFAULT_PYVSM_URL


def stage_portable_bundle(uv: str, portable_dir: Path, uv_py_dir: Path, pyvsm_source: str) -> Path:
    rmtree(portable_dir)
    portable_dir.mkdir(parents=True, exist_ok=True)
    uv_py_dir.mkdir(parents=True, exist_ok=True)

    env = dict(os.environ)
    env["UV_PYTHON_INSTALL_DIR"] = str(uv_py_dir)
    env["UV_PYTHON_PREFERENCE"] = "only-managed"

    print(f"Installing relocatable standalone Python {PYTHON_VERSION} via uv...")
    subprocess.check_call([uv, "python", "install", PYTHON_VERSION, "--no-bin"], env=env)
    py_exe = Path(
        subprocess.check_output([uv, "python", "find", PYTHON_VERSION], env=env, text=True).strip()
    )
    if not py_exe.is_file():
        raise SystemExit(f"Managed Python executable not found: {py_exe}")

    py_root = py_exe.parent if platform.system().lower() == "windows" else py_exe.parent.parent
    runtime_dir = portable_dir / "runtime"
    print(f"Copying standalone Python runtime from {py_root} -> {runtime_dir}...")
    shutil.copytree(py_root, runtime_dir, symlinks=True)

    bundled_py = runtime_dir / ("python.exe" if platform.system().lower() == "windows" else "bin/python3")
    if not bundled_py.exists():
        raise SystemExit(f"Bundled Python missing at {bundled_py}")

    print("Installing PySide6-Essentials, numpy, pyqtgraph, pygdbmi, and pyvsm...")
    deps = ["PySide6-Essentials>=6.6", "numpy", "pyqtgraph", "pygdbmi"]
    subprocess.check_call(
        [uv, "pip", "install", "--python", str(bundled_py), "--break-system-packages", "--no-cache", *deps],
        env=env,
    )
    subprocess.check_call(
        [uv, "pip", "install", "--python", str(bundled_py), "--break-system-packages", "--no-cache", "--no-deps", pyvsm_source],
        env=env,
    )

    # Copy pyvsm-workbench launcher and historical prototype modules into bundle/app
    app_dir = portable_dir / "app"
    app_dir.mkdir(parents=True, exist_ok=True)
    for fname in (
        "__init__.py",
        "main.py",
        "main_prototype.py",
        "openvsm_canonical.py",
        "openvsm_suite.py",
        "proteus_vsm_core.py",
        "LICENSE",
        "README.md",
    ):
        src = ROOT / fname
        if src.is_file():
            shutil.copy2(src, app_dir / fname)
    for dname in ("core", "ui"):
        src_dir = ROOT / dname
        if src_dir.is_dir():
            shutil.copytree(
                src_dir,
                app_dir / dname,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )

    trim_runtime(runtime_dir)

    for fname in ("LICENSE", "README.md"):
        src = ROOT / fname
        if src.is_file():
            shutil.copy2(src, portable_dir / fname)

    return bundled_py


def trim_runtime(runtime_dir: Path) -> None:
    is_win = platform.system().lower() == "windows"
    stdlib_dir = runtime_dir / ("Lib" if is_win else "lib/python3.12")
    site_dir = stdlib_dir / "site-packages"

    for rel in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip", "pydoc_data"):
        rmtree(stdlib_dir / rel)
    rmtree(runtime_dir / "include")
    rmtree(runtime_dir / "share")
    if is_win:
        rmtree(runtime_dir / "tcl")
        rmtree(runtime_dir / "libs")

    pyside = site_dir / "PySide6"
    if pyside.is_dir():
        for sub in ("examples", "include", "typesystems", "translations", "Qt/translations", "Qt/qml", "Qt/libexec"):
            rmtree(pyside / sub)
        for pattern in ("*.pyi", "*.pdb", "designer*", "linguist*", "lrelease*", "lupdate*", "assistant*", "qmllint*", "qmlformat*"):
            for p in pyside.glob(pattern):
                if p.is_file() or p.is_symlink():
                    p.unlink(missing_ok=True)
                elif p.is_dir():
                    rmtree(p)

    for p in list(runtime_dir.rglob("__pycache__")):
        if p.is_dir():
            rmtree(p)
    for p in list(site_dir.glob("numpy/*/tests")) + list(site_dir.glob("numpy/tests")):
        if p.is_dir():
            rmtree(p)
    rmtree(site_dir / "pyqtgraph" / "examples")


def build_monolith(version: str, out_dir: Path, pyvsm_source: str) -> Path:
    uv = find_uv()
    go = find_go()
    os_tag, arch_tag, ext = host_target()

    build_root = ROOT / "build"
    portable_dir = build_root / "portable"
    uv_py_dir = build_root / "uv-python"
    monolith_src = build_root / "monolith-src"
    out_dir.mkdir(parents=True, exist_ok=True)

    stage_portable_bundle(uv, portable_dir, uv_py_dir, pyvsm_source)

    rmtree(monolith_src)
    shutil.copytree(ROOT / "packaging" / "monolith", monolith_src)

    print("Packing portable bundle into payload.tar.gz...")
    subprocess.check_call(
        [
            go, "run", "./cmd/pack",
            "-src", str(portable_dir),
            "-out", str(monolith_src / "payload.tar.gz"),
            "-sha", str(monolith_src / "payload.sha256"),
        ],
        cwd=str(monolith_src),
    )

    out_bin = out_dir / f"pyvsm-workbench-{version}-{os_tag}-{arch_tag}{ext}"
    ldflags = f"-s -w -X main.appName=pyvsm-workbench -X main.appVersion={version}"
    print(f"Building monolithic executable: {out_bin}...")
    subprocess.check_call(
        [go, "build", "-trimpath", "-ldflags", ldflags, "-o", str(out_bin), "."],
        cwd=str(monolith_src),
    )

    subprocess.check_call([str(out_bin), "--version"])
    subprocess.check_call([str(out_bin), "--verify"])
    size_mb = out_bin.stat().st_size / (1024 * 1024)
    print(f"Monolithic portable binary created & verified: {out_bin} ({size_mb:.1f} MB)")
    return out_bin


def main() -> int:
    parser = argparse.ArgumentParser(description="Build single-file monolithic pyvsm-workbench executable")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="Release version string")
    parser.add_argument("--out-dir", default=str(ROOT / "build" / "monolith"), help="Output directory")
    parser.add_argument("--pyvsm-source", default=None, help="pip install spec or local path for pyvsm")
    args = parser.parse_args()
    build_monolith(args.version, Path(args.out_dir), resolve_pyvsm_source(args.pyvsm_source))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
