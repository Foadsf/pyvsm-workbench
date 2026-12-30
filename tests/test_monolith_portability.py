"""Tests for cross-platform vendor-agnostic monolithic binary packaging and release workflows."""

from __future__ import annotations

import importlib.util
import platform
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_builder():
    spec = importlib.util.spec_from_file_location("wb_build_monolith", ROOT / "scripts" / "build_monolith.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_release_workflow_covers_all_six_major_os_arch_targets():
    rel = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for target in (
        "linux-x86_64",
        "linux-aarch64",
        "macos-arm64",
        "macos-x64",
        "windows-x64",
        "windows-arm64",
    ):
        assert target in rel, f"Missing target {target} in release.yml"
    assert "--require-ngspice" in rel
    assert "--self-test" in rel
    assert "SHA256SUMS.txt" in rel
    assert "mingw-w64-clang-aarch64-ngspice" in rel
    assert "mingw-w64-ucrt-x86_64-ngspice" in rel


def test_ci_workflow_present_and_triggers_on_pull_requests():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pull_request:" in ci
    assert "pytest" in ci
    assert "go vet" in ci


def test_builder_xcb_and_ngspice_staging(tmp_path):
    mod = _load_builder()
    sample_ldd = (
        "\tlibxcb-cursor.so.0 => /lib/x86_64-linux-gnu/libxcb-cursor.so.0 (0x00007f)\n"
        "\tlibxkbcommon-x11.so.0 => /lib/x86_64-linux-gnu/libxkbcommon-x11.so.0 (0x00007f)\n"
    )
    libs = mod.xcb_libraries(sample_ldd)
    assert "libxcb-cursor.so.0" in libs

    fake_bin = tmp_path / "fake_ng" / "bin"
    fake_cm = tmp_path / "fake_ng" / "lib" / "ngspice"
    fake_bin.mkdir(parents=True)
    fake_cm.mkdir(parents=True)
    lib_name = "ngspice.dll" if platform.system() == "Windows" else (
        "libngspice.dylib" if platform.system() == "Darwin" else "libngspice.so.0"
    )
    fake_lib = fake_bin / lib_name
    fake_lib.write_bytes(b"FAKE_LIB")
    (fake_cm / "analog.cm").write_bytes(b"FAKE_CM")

    portable = tmp_path / "portable"
    ok = mod.carry_ngspice(portable, ngspice_path=str(fake_lib), require_ngspice=True)
    assert ok is True
    assert (portable / "native" / "libngspice" / lib_name).is_file()
    assert (portable / "native" / "libngspice" / "cm" / "analog.cm").is_file()


def test_go_monolith_launcher_is_static_and_vets_cleanly(tmp_path):
    src = ROOT / "packaging" / "monolith"
    main_go = (src / "main.go").read_text(encoding="utf-8")
    assert "--self-test" in main_go
    assert "NGSPICE_LIBRARY_PATH" in main_go
    assert "NGSPICE_CODE_MODEL_DIR" in main_go
    assert ".portable" in main_go

    go = shutil.which("go")
    if go:
        copy_dir = tmp_path / "monolith"
        shutil.copytree(src, copy_dir)
        (copy_dir / "payload.tar.gz").write_bytes(b"")
        (copy_dir / "payload.sha256").write_text("0" * 64 + "\n", encoding="utf-8")
        for task in ("vet", "test"):          # packaging/monolith/main_test.go
            proc = subprocess.run(
                [go, task, "./..."],
                cwd=str(copy_dir),
                env={**subprocess.os.environ, "CGO_ENABLED": "0"},
                capture_output=True,
                text=True,
            )
            assert proc.returncode == 0, proc.stderr + proc.stdout


def _mach_o(version: int, command: int = 0x32) -> bytes:
    body = struct.pack("<IIIIII", command, 24, 1, version, version, 0) if command == 0x32 else struct.pack("<IIII", command, 16, version, version)
    return struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 1, len(body), 0, 0) + body


def test_build_stops_when_a_file_needs_a_newer_macos(tmp_path):
    mod = _load_builder()
    (tmp_path / "notes.txt").write_text("text")
    (tmp_path / "old.dylib").write_bytes(_mach_o(0x000B0000, 0x24))
    (tmp_path / "libngspice.dylib").write_bytes(_mach_o(0x000E0000))
    assert mod.check_macos_needed(tmp_path, "arm64") == (14, 0)

    # A file for both processors counts with the part for the processor being built.
    intel, arm = _mach_o(0x000D0000), _mach_o(0x001A0000)
    table = struct.pack(">II", 0xCAFEBABE, 2)
    table += struct.pack(">IIIII", 0x01000007, 3, 64, len(intel), 0)
    table += struct.pack(">IIIII", 0x0100000C, 0, 64 + len(intel), len(arm), 0)
    (tmp_path / "both.so").write_bytes(table.ljust(64, b"\0") + intel + arm)
    assert mod.check_macos_needed(tmp_path, "x64") == (14, 0)
    with pytest.raises(SystemExit, match=r"both\.so needs macOS 26\.0"):
        mod.check_macos_needed(tmp_path, "arm64")

    packages = tmp_path / "lib" / "site-packages"          # chosen by the macOS their publisher names
    packages.mkdir(parents=True)
    (tmp_path / "both.so").rename(packages / "both.so")
    assert mod.check_macos_needed(tmp_path, "arm64") == (14, 0)


def test_the_processor_core_is_built_into_the_source_of_pyvsm(tmp_path):
    builder = _load_builder()
    assert builder.with_native_core("pyvsm==1.0", tmp_path) == "pyvsm==1.0"      # not a folder: left to pip
    old, new = tmp_path / "old", tmp_path / "new"
    (new / "scripts").mkdir(parents=True)
    old.mkdir()
    assert builder.with_native_core(str(old), tmp_path) == str(old)
    script = new / "scripts" / "build_native.py"
    script.write_text("import pathlib, sys\npathlib.Path('built').write_text(' '.join(sys.argv[1:]))\n", encoding="utf-8")
    assert builder.with_native_core(str(new), tmp_path, "gcc") == str(new)
    assert (new / "built").read_text() == "--compiler gcc"
    script.write_text("raise SystemExit(1)", encoding="utf-8")
    assert builder.with_native_core(str(new), tmp_path) == str(new)              # only slower without it
    with pytest.raises(SystemExit):
        builder.with_native_core(str(new), tmp_path, "gcc")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_version_from_a_repository_is_checked_out(tmp_path, monkeypatch):
    builder, calls = _load_builder(), []
    monkeypatch.setattr(builder.subprocess, "check_call", lambda command, **_: calls.append(command))
    source = "git+https://github.com/Foadsf/pyvsm.git@v0.6.0"
    assert builder.with_native_core(source, tmp_path) == source                  # nothing was cloned here
    assert calls[0][-2:] == ["https://github.com/Foadsf/pyvsm.git", str(tmp_path / "pyvsm-source")]
    assert calls[1][-2:] == ["v0.6.0", "--"]
