"""Private Rust toolchain, and a linker for computers that lack one."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import ssl
import subprocess
import sys
import sysconfig
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import truststore

RUST_VERSION = "1.100.1"
RUSTUP_VERSION = "1.29.3"
ZIG_VERSION = "0.17.1"

# Settings from the user's own Rust work that would change our builds.
_IGNORED_ENV = (
    "CARGO_BUILD_TARGET",
    "CARGO_ENCODED_RUSTFLAGS",
    "CARGO_TARGET_DIR",
    "RUSTC",
    "RUSTC_WRAPPER",
    "RUSTFLAGS",
)


class ToolchainError(Exception):
    """Setup failed. The message is written for the user and shown as is."""


@dataclass(frozen=True)
class _Target:
    triple: str
    zig_target: str
    zig_wheel: str


_TARGETS = {
    # glibc 2.17 is the oldest that Rust supports, so the wheels run anywhere.
    "linux-x86_64": _Target(
        "x86_64-unknown-linux-gnu", "x86_64-linux-gnu.2.17", "musllinux_1_1_x86_64.whl"
    ),
    "linux-aarch64": _Target(
        "aarch64-unknown-linux-gnu",
        "aarch64-linux-gnu.2.17",
        "musllinux_1_1_aarch64.whl",
    ),
    "macosx-x86_64": _Target(
        "x86_64-apple-darwin", "x86_64-macos.11.0-none", "macosx_13_0_x86_64.whl"
    ),
    "macosx-arm64": _Target(
        "aarch64-apple-darwin", "aarch64-macos.11.0-none", "macosx_13_0_arm64.whl"
    ),
    "win-amd64": _Target(
        "x86_64-pc-windows-gnu", "x86_64-windows-gnu", "win_amd64.whl"
    ),
}


@dataclass(frozen=True)
class Toolchain:
    """A ready Rust setup.

    Attributes:
        env: Full environment to run cargo and maturin with.
        linker: Whether the computer's own linker is used, or zig.
    """

    env: dict[str, str]
    linker: Literal["system", "zig"]


def default_cache_dir() -> Path:
    """Return the per-user folder for downloads and builds."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "rust2py-bindings"


def ensure_toolchain(cache: Path) -> Toolchain:
    """Install whatever is missing and return a setup that can build.

    Args:
        cache: Folder that holds the private Rust and zig.

    Raises:
        ToolchainError: If this computer is unsupported or a download fails.
    """
    target = _current_target()
    has_linker = _has_system_linker()
    triple = target.triple
    if has_linker and sys.platform == "win32":
        triple = triple.replace("-gnu", "-msvc")

    env = {k: v for k, v in os.environ.items() if k.upper() not in _IGNORED_ENV}
    cargo_home = cache / "cargo"
    env["CARGO_HOME"] = str(cargo_home)
    env["RUSTUP_HOME"] = str(cache / "rustup")
    env["RUSTUP_TOOLCHAIN"] = f"{RUST_VERSION}-{triple}"
    _prepend_path(env, cargo_home / "bin")
    _install_rust(cache, triple, env)

    if not has_linker:
        _use_zig(cache, target, env)
    return Toolchain(env, "system" if has_linker else "zig")


def _current_target() -> _Target:
    name = sysconfig.get_platform()
    if name.startswith("macosx"):
        # A universal2 Python reports both, so ask which one is running.
        name = f"macosx-{platform.machine()}"
    if name not in _TARGETS or (
        name.startswith("linux") and platform.libc_ver()[0] != "glibc"
    ):
        raise ToolchainError(f"This kind of computer is not supported yet ({name}).")
    return _TARGETS[name]


def _has_system_linker() -> bool:
    if sys.platform == "win32":
        return _has_visual_studio()
    # Without Apple's tools, running cc opens an install window. Ask first.
    if sys.platform == "darwin" and not _succeeds(["xcode-select", "-p"]):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp, "main.c")
        source.write_text("int main(void) { return 0; }\n")
        return _succeeds(["cc", str(source), "-o", str(Path(tmp, "main"))])


def _has_visual_studio() -> bool:
    program_files = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    vswhere = Path(program_files, "Microsoft Visual Studio/Installer/vswhere.exe")
    if not vswhere.exists():
        return False
    found = subprocess.run(
        [
            str(vswhere),
            "-products",
            "*",
            "-requires",
            "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
            "-property",
            "installationPath",
        ],
        capture_output=True,
        text=True,
    )
    return bool(found.stdout.strip())


def _install_rust(cache: Path, triple: str, env: dict[str, str]) -> None:
    exe = ".exe" if sys.platform == "win32" else ""
    if _succeeds([str(cache / "cargo/bin" / f"cargo{exe}"), "--version"], env):
        return
    url = (
        f"https://static.rust-lang.org/rustup/archive/{RUSTUP_VERSION}"
        f"/{triple}/rustup-init{exe}"
    )
    sha256 = _fetch(f"{url}.sha256").decode().split()[0]
    installer = cache / f"rustup-init{exe}"
    _download(url, sha256, installer)
    installer.chmod(0o755)
    result = subprocess.run(
        [
            str(installer),
            "-y",
            "--no-modify-path",
            "--profile",
            "minimal",
            "--default-host",
            triple,
            "--default-toolchain",
            env["RUSTUP_TOOLCHAIN"],
        ],
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if result.returncode != 0:
        (cache / "rust-install.log").write_text(result.stderr, encoding="utf-8")
        raise ToolchainError(
            "Rust could not be installed. Check your internet connection and free "
            f"disk space, then try again.\nFull log: {cache / 'rust-install.log'}"
        )


def _use_zig(cache: Path, target: _Target, env: dict[str, str]) -> None:
    zig = _install_zig(cache, target)
    # maturin carries the code that adapts rustc's linker arguments for zig. The
    # scripts go through it, and cover build scripts as well as the final link.
    env["CARGO_ZIGBUILD_ZIG_PATH"] = str(zig)
    env["RUST2PY_PYTHON"] = sys.executable
    scripts = cache / "zig-scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    compile_args = f"-- -g -fno-sanitize=all -target {target.zig_target}"
    commands = {
        "cc": f"cc {compile_args}",
        "c++": f"c++ {compile_args}",
        "ar": "ar",
        "ranlib": "ranlib",
        "dlltool": "dlltool",
    }
    for name, command in commands.items():
        if sys.platform == "win32":
            script = scripts / f"{name}.bat"
            text = f'@"%RUST2PY_PYTHON%" -m maturin zig {command} %*\r\n'
        else:
            script = scripts / name
            text = f'#!/bin/sh\nexec "$RUST2PY_PYTHON" -m maturin zig {command} "$@"\n'
        script.write_text(text, newline="")
        script.chmod(0o755)

    if sys.platform == "win32":
        triple = target.triple.replace("-", "_")
        env[f"CARGO_TARGET_{triple.upper()}_LINKER"] = str(scripts / "cc.bat")
        env["CARGO_ENCODED_RUSTFLAGS"] = f"-Cdlltool={scripts / 'dlltool.bat'}"
        env[f"CC_{triple}"] = str(scripts / "cc.bat")
        env[f"CXX_{triple}"] = str(scripts / "c++.bat")
        env[f"AR_{triple}"] = str(scripts / "ar.bat")
        env[f"RANLIB_{triple}"] = str(scripts / "ranlib.bat")
    else:
        _prepend_path(env, scripts)


def _install_zig(cache: Path, target: _Target) -> Path:
    folder = cache / f"zig-{ZIG_VERSION}"
    zig = folder / "ziglang" / ("zig.exe" if sys.platform == "win32" else "zig")
    if zig.exists():
        return zig
    release = json.loads(_fetch(f"https://pypi.org/pypi/ziglang/{ZIG_VERSION}/json"))
    wheel = next(f for f in release["urls"] if f["filename"].endswith(target.zig_wheel))
    archive = cache / wheel["filename"]
    _download(wheel["url"], wheel["digests"]["sha256"], archive)
    # Unpack next to the final place and rename, so a half-done copy is never used.
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(Path(tmp, "zig"))
        Path(tmp, "zig", zig.relative_to(folder)).chmod(0o755)
        os.replace(Path(tmp, "zig"), folder)
    archive.unlink()
    return zig


def _fetch(url: str) -> bytes:
    # python.org's macOS builds ship without certificates, so use the system's.
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        with urllib.request.urlopen(url, timeout=60, context=context) as response:
            data: bytes = response.read()
            return data
    except OSError as error:
        raise ToolchainError(
            f"Could not download {url}\n{error}\n"
            "Check your internet connection and try again."
        ) from error


def _download(url: str, sha256: str, destination: Path) -> None:
    data = _fetch(url)
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ToolchainError(f"The download from {url} was damaged. Try again.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)


def _prepend_path(env: dict[str, str], folder: Path) -> None:
    env["PATH"] = os.pathsep.join([str(folder), env.get("PATH", "")])


def _succeeds(command: list[str], env: dict[str, str] | None = None) -> bool:
    if shutil.which(command[0]) is None:
        return False
    return subprocess.run(command, env=env, capture_output=True).returncode == 0
