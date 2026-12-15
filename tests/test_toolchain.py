import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from rust2py_bindings import toolchain
from rust2py_bindings.toolchain import FALLBACK_RUST, ToolchainError, find_rust

HELLO = Path(__file__).parent / "hello"


def fake_rustc(
    monkeypatch: pytest.MonkeyPatch,
    default: str,
    fallback: str | None = None,
    link_error: str | None = None,
) -> None:
    """Pretend these Rust versions are installed."""

    def run(args: list[str], env: dict[str, str]) -> CompletedProcess[str]:
        if args != ["--version"]:
            return CompletedProcess(args, int(link_error is not None), "", link_error)
        use_fallback = env.get("RUSTUP_TOOLCHAIN") == FALLBACK_RUST
        version = fallback if use_fallback else default
        if version is None:
            return CompletedProcess(args, 1, "", "error: not installed")
        return CompletedProcess(args, 0, f"rustc {version} (abc 2026-01-01)\n", "")

    monkeypatch.delenv("RUSTUP_TOOLCHAIN", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: name)
    monkeypatch.setattr(toolchain, "_rustc", run)


def test_builds_a_module_that_imports(tmp_path: Path) -> None:
    project = tmp_path / "hello"
    shutil.copytree(HELLO, project, ignore=shutil.ignore_patterns("target"))
    build = subprocess.run(
        [sys.executable, "-m", "maturin", "build", "-i", sys.executable]
        + ["--out", str(tmp_path / "out")],
        cwd=project,
        env=find_rust(),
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


def test_rust_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(ToolchainError, match=r"rustup\.rs"):
        find_rust()


@pytest.mark.parametrize("version", ["1.99.0", "1.100.1"])
def test_default_rust_is_used(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    fake_rustc(monkeypatch, default=version)
    assert "RUSTUP_TOOLCHAIN" not in find_rust()


@pytest.mark.parametrize("version", ["1.9.0", "1.98.0", "1.101.0", "2.0.0"])
def test_other_versions(monkeypatch: pytest.MonkeyPatch, version: str) -> None:
    fake_rustc(monkeypatch, default=version)
    with pytest.raises(ToolchainError, match=f"toolchain install {FALLBACK_RUST}"):
        find_rust()

    fake_rustc(monkeypatch, default=version, fallback=FALLBACK_RUST)
    assert find_rust()["RUSTUP_TOOLCHAIN"] == FALLBACK_RUST


def test_missing_linker(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_rustc(monkeypatch, default="1.100.1", link_error="linker `cc` not found")
    with pytest.raises(ToolchainError, match="missing linker") as error:
        find_rust()
    assert toolchain._LINKER_HELP[sys.platform] in str(error.value)
