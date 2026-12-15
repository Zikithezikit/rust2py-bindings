"""Finds the user's Rust and checks that it can build."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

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


class ToolchainError(Exception):
    """Rust can't be used. The message is written for the user and shown as is."""


def find_rust() -> dict[str, str]:
    """Return the environment to run cargo and maturin with.

    Raises:
        ToolchainError: If Rust or its linker is missing, or the version is one
            this release can't work with.
    """
    if not shutil.which("cargo") or not shutil.which("rustc"):
        raise ToolchainError(
            "Rust is not installed. Install it from https://rustup.rs, open a new "
            "terminal and try again."
        )

    env = dict(os.environ)
    version = _rust_version(env)
    if not _is_supported(version):
        # Ask for the fallback, but don't let rustup download it unasked.
        fallback = {
            **env,
            "RUSTUP_TOOLCHAIN": FALLBACK_RUST,
            "RUSTUP_AUTO_INSTALL": "0",
        }
        if not _is_supported(_rust_version(fallback)):
            raise ToolchainError(_wrong_version_message(version))
        env = fallback

    _check_linker(env)
    return env


def _rust_version(env: dict[str, str]) -> tuple[int, int] | None:
    result = _rustc(["--version"], env)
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


def _check_linker(env: dict[str, str]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp, "main.rs")
        source.write_text("fn main() {}\n")
        result = _rustc([str(source), "-o", str(Path(tmp, "main.exe"))], env)
    if result.returncode != 0:
        raise ToolchainError(
            "Rust is installed, but it can't build programs yet. The usual reason "
            f"is a missing linker.\n{_LINKER_HELP.get(sys.platform, '')}\n\n"
            f"Rust said:\n{result.stderr.strip()}"
        )


def _rustc(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["rustc", *args],
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
