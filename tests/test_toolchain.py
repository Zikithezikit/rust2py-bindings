import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from rust2py_bindings import toolchain
from rust2py_bindings.toolchain import ToolchainError, ensure_toolchain

HELLO = Path(__file__).parent / "hello"


def test_builds_a_module_that_imports(tmp_path: Path) -> None:
    ready = ensure_toolchain(toolchain.default_cache_dir())
    # CI sets this where it has hidden the compilers, to be sure zig was used.
    assert ready.linker == os.environ.get("EXPECTED_LINKER", ready.linker)

    project = tmp_path / "hello"
    shutil.copytree(HELLO, project, ignore=shutil.ignore_patterns("target"))
    build = subprocess.run(
        [sys.executable, "-m", "maturin", "build", "-i", sys.executable]
        + ["--out", str(tmp_path / "out")],
        cwd=project,
        env=ready.env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    assert build.returncode == 0, build.stderr

    (wheel,) = (tmp_path / "out").glob("*.whl")
    with zipfile.ZipFile(wheel) as zf:
        zf.extractall(tmp_path / "site")
    result = subprocess.run(
        [sys.executable, "-c", "import hello; print(hello.add(2, 3))"],
        env={**os.environ, "PYTHONPATH": str(tmp_path / "site")},
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == "5", result.stderr


def test_user_rust_settings_do_not_leak_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUSTFLAGS", "--not-a-flag")
    monkeypatch.setenv("RUSTUP_TOOLCHAIN", "nightly")
    monkeypatch.setattr(toolchain, "_install_rust", lambda *args: None)
    monkeypatch.setattr(toolchain, "_has_system_linker", lambda: True)
    env = ensure_toolchain(Path("cache")).env
    assert "RUSTFLAGS" not in env
    assert env["RUSTUP_TOOLCHAIN"].startswith(toolchain.RUST_VERSION)


def test_damaged_download_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(toolchain, "_fetch", lambda url: b"damaged")
    expected = hashlib.sha256(b"original").hexdigest()
    with pytest.raises(ToolchainError, match="damaged"):
        toolchain._download("https://example.com/f", expected, tmp_path / "f")
    assert not (tmp_path / "f").exists()


def test_unsupported_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sysconfig.get_platform", lambda: "linux-s390x")
    with pytest.raises(ToolchainError, match="linux-s390x"):
        ensure_toolchain(Path("cache"))
