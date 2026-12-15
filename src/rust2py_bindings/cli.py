"""The ``rust2py-bindings`` command."""

from __future__ import annotations

import argparse
import errno
import io
import os
import shutil
import sys
import tempfile
import traceback
from importlib.metadata import version as installed_version
from pathlib import Path

from rust2py_bindings import package as packaging
from rust2py_bindings.api import read_crate
from rust2py_bindings.bindings import make_plan
from rust2py_bindings.errors import UserError
from rust2py_bindings.mapping import Reason
from rust2py_bindings.project import (
    DISK_FULL,
    Cargo,
    Request,
    Target,
    cargo_toml,
    find_target,
    parse_request,
    random_generator,
)
from rust2py_bindings.prune import Outcome, prune
from rust2py_bindings.toolchain import find_rust

EXIT_FAILED = 1
EXIT_BUG = 3  # argparse uses 2 for a wrong command line.
EXIT_INTERRUPTED = 130

# Windows doesn't have the second one everywhere.
_DISK_FULL_CODES = (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))


def main(argv: list[str] | None = None) -> int:
    """Run the command and return its exit code."""
    for stream in (sys.stdout, sys.stderr):
        # A name this terminal can't show is no reason to fail.
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")
    args = _parser().parse_args(argv)
    try:
        request = parse_request(args.crate, args.features)
        project = packaging.Project(args.project) if args.project else None
        with tempfile.TemporaryDirectory(
            dir=_private_folder(), ignore_cleanup_errors=True
        ) as folder:
            _wrap(request, project, Path(folder), list_skipped=args.why)
    except UserError as error:
        _fail(str(error), error.log)
        return EXIT_FAILED
    except KeyboardInterrupt:
        _fail("Stopped.", "")
        return EXIT_INTERRUPTED
    except Exception as error:  # noqa: BLE001 - The last resort: log it, not a traceback.
        if isinstance(error, OSError) and error.errno in _DISK_FULL_CODES:
            _fail(DISK_FULL, "")
            return EXIT_FAILED
        _fail(
            "Something went wrong inside rust2py-bindings. Please report it with the "
            "log: https://github.com/Zikithezikit/rust2py-bindings/issues",
            traceback.format_exc(),
        )
        return EXIT_BUG
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rust2py-bindings",
        description="Turn a Rust crate into a Python package.",
        epilog="Examples: rust2py-bindings semver   "
        "rust2py-bindings regex@1.12.0   rust2py-bindings ./my-crate",
    )
    parser.add_argument(
        "crate",
        help="a name from crates.io, with @VERSION if you want, or a crate's folder",
    )
    parser.add_argument(
        "--project",
        type=Path,
        metavar="FOLDER",
        help="write a project to keep and build on, instead of installing the package",
    )
    parser.add_argument(
        "--features",
        default="",
        metavar="A,B",
        help="optional parts of the crate to switch on",
    )
    parser.add_argument(
        "--why", action="store_true", help="list everything left out, and the reason"
    )
    parser.add_argument(
        "--version", action="version", version=installed_version("rust2py-bindings")
    )
    return parser


def _private_folder() -> Path | None:
    """Return a folder for building that nobody else can write to.

    Cargo runs programs named in the settings files of every folder above a
    project. On Linux anyone can put such a file in /tmp. Elsewhere the folder
    for temporary files belongs to the user already.
    """
    if sys.platform != "linux":
        return None
    cache = os.environ.get("XDG_CACHE_HOME", "")
    # The standard says to ignore a relative path here.
    base = Path(cache) if os.path.isabs(cache) else Path.home() / ".cache"
    folder = base / "rust2py-bindings"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)  # Also if it was there already.
    except OSError as error:
        raise UserError(
            f"Could not create {folder} to build in. Set XDG_CACHE_HOME to a folder "
            "of yours that can be written to."
        ) from error
    return folder


def _wrap(
    request: Request,
    project: packaging.Project | None,
    folder: Path,
    *,
    list_skipped: bool,
) -> None:
    cargo = Cargo(folder, find_rust(folder))
    (folder / "src").mkdir()
    (folder / "src" / "lib.rs").touch()
    manifest = folder / "Cargo.toml"
    manifest.write_text(cargo_toml(request, "placeholder"), encoding="utf-8")
    target = find_target(request, cargo.metadata())
    package = project.package if project else import_name(target.name)
    manifest.write_text(cargo_toml(request, package, target), encoding="utf-8")

    if request.path is None:
        _say(
            f"Building {target.name} {target.version} runs code from its authors on "
            "your computer. Only wrap crates you trust."
        )
    _say(f"Reading {target.name} {target.version}")
    crate = read_crate(cargo.describe(target))
    has_rng = bool(random_generator(target))
    _say("Finding out what works in Python")
    outcome = prune(cargo, target, make_plan(crate, package, has_rng=has_rng), package)
    name = package if project else f"rust2py-bindings-{target.name}"
    packaging.write_package(folder, target, package, name, outcome.bindings, crate.docs)
    _say("Building the package. This can take a few minutes")
    wheel = packaging.build_wheel(cargo, target)
    _say("Testing that it imports")
    packaging.check_import(cargo, wheel, package)

    done = _deliver(cargo, wheel, request, project, target, package)
    print(f"\n{_summary(target, outcome)}\n{done}")
    if outcome.skipped:
        print(_skipped(outcome.skipped, everything=list_skipped))


def import_name(crate: str) -> str:
    """Return the name a crate gets in Python, such as ``semver_rs``."""
    name = crate.replace("-", "_").lower()
    return name if name.endswith("_rs") else f"{name}_rs"


def _deliver(
    cargo: Cargo,
    wheel: Path,
    request: Request,
    project: packaging.Project | None,
    target: Target,
    package: str,
) -> str:
    """Install the package or save it, and say how to go on."""
    if project is not None:
        missing = project.save(cargo.folder, request, target)
        lines = [f"The project is in {project.folder}"]
        if missing:
            lines += ["Its Cargo.toml is yours, so it wasn't changed. It needs:"]
            lines += [f"  {line}" for line in missing]
        lines += ["Install it with:", f"  pip install -e {project.folder}"]
        return "\n".join(lines)
    if packaging.can_install():
        packaging.install(cargo, wheel)
        return f"It is installed. Try it:\n  import {package}"
    saved = Path.cwd() / wheel.name
    shutil.copyfile(wheel, saved)
    where = "where you want to use it"
    if "-abi3-" not in wheel.name:
        version = ".".join(map(str, sys.version_info[:2]))
        where = f"in a free-threaded Python {version}, the only kind it works with"
    return f"Install it {where}:\n  pip install {saved}\nThen:\n  import {package}"


def _summary(target: Target, outcome: Outcome) -> str:
    counts = {"class": 0, "function": 0, "method": 0}
    for binding in outcome.bindings:
        if binding.kind in counts:
            counts[binding.kind] += 1
    parts = [
        f"{count} {name if count == 1 else plural}"
        for (name, count), plural in zip(
            counts.items(), ("classes", "functions", "methods"), strict=True
        )
        if count
    ]
    return f"{target.name} {target.version} works in Python: {', '.join(parts)}."


def _skipped(skipped: dict[str, Reason], *, everything: bool) -> str:
    """Explain what was left out, as counts or item by item."""
    names: dict[Reason, list[str]] = {}
    for name, reason in skipped.items():
        names.setdefault(reason, []).append(name)
    groups = sorted(names.items(), key=lambda group: -len(group[1]))
    if not everything:
        lines = [f"  {len(group):>4}  {reason.value}" for reason, group in groups]
        return "\n".join(["\nLeft out (--why lists them):", *lines])
    lines = ["\nLeft out:"]
    for reason, group in groups:
        lines += [f"  {reason.value}:", *(f"    {name}" for name in sorted(group))]
    return "\n".join(lines)


def _say(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _fail(message: str, log: str) -> None:
    _say(f"\n{message}")
    if not log:
        return
    # Not a fixed name: others could have put something there first.
    handle, name = tempfile.mkstemp(prefix="rust2py-bindings-", suffix=".log")
    with os.fdopen(handle, "w", encoding="utf-8", errors="replace") as file:
        file.write(log)
    _say(f"Log: {name}")
