"""Builds the Python package, tests it, and installs it or writes it as a project."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import sysconfig
import zipfile
from dataclasses import replace
from importlib.metadata import version as installed_version
from pathlib import Path

from rust2py_bindings import import_check
from rust2py_bindings.bindings import Binding
from rust2py_bindings.errors import UserError
from rust2py_bindings.generate import MARKER, python_files, stub_source
from rust2py_bindings.project import Cargo, Request, Target, cargo_toml, toml_string
from rust2py_bindings.toolchain import find_program

IMPORT_TIMEOUT = 120  # Seconds. A package that takes longer to import is broken.

_GITIGNORE = "/target/\n__pycache__/\n*.so\n*.pyd\n"


def write_package(
    folder: Path,
    target: Target,
    package: str,
    distribution: str,
    bindings: list[Binding],
    docs: str,
) -> None:
    """Write everything but the Rust code into the generated project."""
    source = folder / "python" / package
    for path, text in python_files(bindings, docs).items():
        _write(source / path, text)
    _write(source / "_native.pyi", stub_source(bindings))
    _write(source / "py.typed", "")
    description = f"Python bindings for the Rust crate {target.name}"
    lines = [
        "[build-system]",
        f'requires = ["maturin=={installed_version("maturin")}"]',
        'build-backend = "maturin"',
        "",
        "[project]",
        f'name = "{distribution}"',
        f'version = "{python_version(target.version)}"',
        f"description = {toml_string(description)}",
        'requires-python = ">=3.10"',
        "",
        "[tool.maturin]",
        f'module-name = "{package}._native"',
        'python-source = "python"',
        "",
    ]
    _write(folder / "pyproject.toml", "\n".join(lines))


def python_version(version: str) -> str:
    """Write a crate's version the way Python packages need it."""
    match = re.match(r"(\d+\.\d+\.\d+)(?:-([0-9A-Za-z.-]+))?", version)
    if match is None:
        return "0.0.0"
    if match[2] is None:
        return match[1]
    stage = re.match(r"(alpha|beta|rc|pre)\.?(\d*)", match[2])
    if stage is None:
        return f"{match[1]}.dev0"
    letter = {"alpha": "a", "beta": "b"}.get(stage[1], "rc")
    return f"{match[1]}{letter}{int(stage[2] or 0)}"


def build_wheel(cargo: Cargo, target: Target) -> Path:
    """Build the project and return the wheel.

    Raises:
        UserError: If it doesn't build.
    """
    out = cargo.folder / "wheel"
    command = [sys.executable, "-m", "maturin", "build", "--release"]
    command += ["--interpreter", sys.executable, "--out", str(out)]
    if sys.platform == "linux":
        # The wheel is for this computer, so it needn't run on older systems.
        command += ["--compatibility", "linux"]
    result = _run(command, cargo.folder, cargo.env)
    cargo.log.append(f"$ maturin build\n{result.stderr}")
    wheels = list(out.glob("*.whl"))
    if result.returncode != 0 or len(wheels) != 1:
        raise cargo.failure(
            f"{target.name} compiles, but building the finished package failed. "
            "The log has the details."
        )
    return wheels[0]


def check_import(cargo: Cargo, wheel: Path, package: str) -> None:
    """Import the wheel in a clean Python process and compare it with its stub.

    Raises:
        UserError: If it doesn't import, or isn't what the stub says.
    """
    site = cargo.folder / "site"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    command = [sys.executable, "-I", "-S", str(Path(import_check.__file__))]
    try:
        result = _run(
            [*command, str(site), package], cargo.folder, cargo.env, IMPORT_TIMEOUT
        )
    except subprocess.TimeoutExpired:
        raise cargo.failure("The package was built, but importing it hangs.") from None
    cargo.log.append(f"$ import {package}\n{result.stderr}")
    if result.returncode != 0:
        raise cargo.failure(
            "The package was built, but it doesn't work when imported. "
            "The log has the details."
        )


def can_install() -> bool:
    """Return whether a package installed next to this tool is of any use."""
    prefix = Path(sys.prefix)
    # Tools run by pipx and uv live in an environment that nobody imports from.
    if (prefix / "pipx_metadata.json").exists() or (
        prefix / "uv-receipt.toml"
    ).exists():
        return False
    if {"archive-v0", "environments-v2", "builds-v0"} & set(prefix.parts):
        return False
    in_environment = sys.prefix != sys.base_prefix
    marker = Path(sysconfig.get_path("stdlib"), "EXTERNALLY-MANAGED")
    return in_environment or not marker.exists()


def install(cargo: Cargo, wheel: Path) -> None:
    """Install the wheel next to this tool.

    Raises:
        UserError: If that fails.
    """
    options = ["--quiet", "--no-deps", "--force-reinstall", str(wheel)]
    command = [sys.executable, "-m", "pip", "install", *options]
    if _run(
        [sys.executable, "-m", "pip", "--version"], cargo.folder, cargo.env
    ).returncode:
        uv = find_program("uv")
        if uv is None:
            raise UserError(
                "pip is missing from this Python, so the package can't be installed. "
                f"Run this, then try again:\n  {sys.executable} -m ensurepip"
            )
        command = [uv, "pip", "install", "--python", sys.executable, *options]
    result = _run(command, cargo.folder, cargo.env)
    cargo.log.append(f"$ install\n{result.stderr}")
    if result.returncode != 0:
        raise cargo.failure("The package was built, but could not be installed.")


class Project:
    """A folder the user keeps, with files of ours and files of theirs."""

    def __init__(self, folder: Path) -> None:
        """Look at the folder, and refuse if it is something else.

        Raises:
            UserError: If writing there could destroy the user's work.
        """
        self.folder = folder.resolve()
        source = self.folder / "src" / "lib.rs"
        self.is_new = not source.exists()
        if not self.is_new:
            with source.open(encoding="utf-8", errors="replace") as file:
                if MARKER not in file.readline():
                    raise UserError(
                        f"{source} wasn't written by this tool, so it won't be "
                        "replaced. Choose another folder."
                    )
        elif taken := [
            name
            for name in ("Cargo.toml", "pyproject.toml", "python")
            if (self.folder / name).exists()
        ]:
            raise UserError(
                f"{self.folder} already has {' and '.join(taken)}. Choose a new folder."
            )
        self.package = self._package()

    def _package(self) -> str:
        """Return the import name: the existing package's, or the folder's."""
        existing = list(self.folder.glob("python/*/_native.pyi"))
        if len(existing) == 1:
            return existing[0].parent.name
        name = re.sub(r"[-. ]+", "_", self.folder.name).lower()
        if (
            not re.fullmatch(r"[a-z][a-z0-9_]*", name)
            or name in sys.stdlib_module_names
        ):
            raise UserError(
                f"The folder's name becomes the package's name, and \"{name}\" can't "
                "be one. Use letters, digits and underscores, such as my_package."
            )
        return name

    def save(self, built: Path, request: Request, target: Target) -> list[str]:
        """Copy a tested project here, leaving the user's files alone.

        Args:
            built: The folder it was built in.
            request: What the user asked for.
            target: The crate that was wrapped.

        Returns:
            Lines that the user's ``Cargo.toml`` needs, but doesn't have.
        """
        if request.path is not None:
            request = replace(request, path=_relative(request.path, self.folder))
        manifest = cargo_toml(request, self.package, target)
        stub = Path("python", self.package, "_native.pyi")
        files = [Path("src", "lib.rs"), stub]
        if self.is_new:
            files += [Path("pyproject.toml"), Path("Cargo.lock")]
            python = built / "python"
            files += [
                path.relative_to(built)
                for path in sorted(python.rglob("*"))
                if path.is_file() and path.name != "_native.pyi"
            ]
            _write(self.folder / "Cargo.toml", manifest)
            if not (self.folder / ".gitignore").exists():
                _write(self.folder / ".gitignore", _GITIGNORE)
        for file in files:
            _write(self.folder / file, (built / file).read_text(encoding="utf-8"))
        present = (self.folder / "Cargo.toml").read_text(encoding="utf-8").splitlines()
        wanted = manifest.split("[dependencies]\n")[1].split("\n\n")[0].splitlines()
        return [line for line in wanted if line not in present]


def _relative(path: Path, start: Path) -> Path:
    try:
        return Path(os.path.relpath(path, start))
    except ValueError:  # On another drive.
        return path


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _run(
    command: list[str],
    folder: Path,
    env: dict[str, str],
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
