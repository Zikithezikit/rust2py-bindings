"""Finds the user's Rust and checks that it can build."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from rust2py_bindings.errors import UserError

# The JSON that rustdoc writes changes between Rust releases. These all write
# format 61, the one we read.
OLDEST_RUST = (1, 99)
NEWEST_RUST = (1, 100)
# Used when the default Rust is outside that range and rustup has this one.
FALLBACK_RUST = "1.100.1"

_LINKER_HELP = {
    "win32": (
        'Install "Build Tools for Visual Studio" and choose "Desktop development '
        'with C++":\n  https://visualstudio.microsoft.com/downloads/'
    ),
    "darwin": "Run this, then try again:\n  xcode-select --install",
    "linux": (
        "Install a C compiler, then try again. On Debian or Ubuntu:\n"
        "  sudo apt install build-essential"
    ),
}


def find_rust(folder: Path) -> dict[str, str]:
    """Return the environment to run cargo and maturin with.

    Args:
        folder: Where the build will happen. rustup picks a version by folder.

    Raises:
        UserError: If Rust or its linker is missing, or the version is one
            this release can't work with.
    """
    if not find_program("cargo") or not find_program("rustc"):
        raise UserError(
            "Rust is not installed. Install it from https://rustup.rs, open a new "
            "terminal and try again."
        )

    env = dict(os.environ)
    version = _rust_version(folder, env)
    if not _is_supported(version):
        # Ask for the fallback, but don't let rustup download it unasked.
        fallback = {
            **env,
            "RUSTUP_TOOLCHAIN": FALLBACK_RUST,
            "RUSTUP_AUTO_INSTALL": "0",
        }
        if not _is_supported(_rust_version(folder, fallback)):
            raise UserError(_wrong_version_message(version))
        env = fallback

    _check_linker(folder, env)
    return env


def find_program(name: str) -> str | None:
    """Return the full path of a program on the PATH.

    Windows looks in the current folder first. That may be a crate somebody
    downloaded, with a ``cargo.exe`` of its own, so only full paths count here.
    """
    file = f"{name}.exe" if sys.platform == "win32" else name
    for folder in os.get_exec_path():
        if os.path.isabs(folder) and (found := shutil.which(Path(folder, file))):
            return str(found)
    return None


def _rust_version(folder: Path, env: dict[str, str]) -> tuple[int, int] | None:
    result = _rustc(["--version"], folder, env)
    match = re.match(r"rustc (\d+)\.(\d+)", result.stdout)
    if result.returncode != 0 or match is None:
        return None
    return int(match[1]), int(match[2])


def _is_supported(version: tuple[int, int] | None) -> bool:
    return version is not None and OLDEST_RUST <= version <= NEWEST_RUST


def _wrong_version_message(version: tuple[int, int] | None) -> str:
    found = "could not be read" if version is None else f"is {version[0]}.{version[1]}"
    return (
        f"Your Rust version {found}. This release works with "
        f"{OLDEST_RUST[0]}.{OLDEST_RUST[1]} to {NEWEST_RUST[0]}.{NEWEST_RUST[1]}.\n"
        "Run this, then try again. Your default Rust stays as it is:\n"
        f"  rustup toolchain install {FALLBACK_RUST}"
    )


def _check_linker(folder: Path, env: dict[str, str]) -> None:
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        source = Path(tmp, "main.rs")
        source.write_text("fn main() {}\n")
        result = _rustc([str(source), "-o", str(Path(tmp, "main.exe"))], folder, env)
    if result.returncode != 0:
        raise UserError(
            "Rust is installed, but it can't build programs yet. The usual reason "
            f"is a missing linker.\n{_LINKER_HELP.get(sys.platform, '')}\n\n"
            f"Rust said:\n{result.stderr.strip()}"
        )


def _rustc(
    args: list[str], folder: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [find_program("rustc") or "rustc", *args],
        cwd=folder,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
