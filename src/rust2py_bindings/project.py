"""Runs cargo on the generated Rust project."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import sysconfig
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from rust2py_bindings.api import Json
from rust2py_bindings.errors import UserError
from rust2py_bindings.toolchain import find_program

PYO3_VERSION = "0.30.1"

_CRATE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_VERSION = re.compile(r"\d+(\.\d+){0,2}(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?")
_FEATURE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_+.-]*")
_DISK_FULL = re.compile(
    "No space left on device|quota exceeded|not enough space on the disk", re.I
)
DISK_FULL = "The disk is full. Free about 1 GB and try again."
_LIBRARY_KINDS = {"lib", "rlib", "dylib"}

# How to make a random generator for each release of `rand_core`: the features it
# needs, other dependencies, and the type and value.
_RANDOM = {
    "0.6": ("getrandom", {}, "rand_core::OsRng", "rand_core::OsRng"),
    "0.9": (
        "os_rng",
        {},
        "rand_core::UnwrapErr<rand_core::OsRng>",
        "rand_core::UnwrapErr(rand_core::OsRng)",
    ),
    "0.10": (
        "",
        {"getrandom": '{ version = "0.4", features = ["sys_rng"] }'},
        "rand_core::UnwrapErr<getrandom::SysRng>",
        "rand_core::UnwrapErr(getrandom::SysRng)",
    ),
}


@dataclass(frozen=True)
class Request:
    """What the user asked to wrap.

    Attributes:
        crate: The crate's name on crates.io, or an empty string for a folder.
        version: The wanted version, or an empty string for the newest.
        path: The folder of a local crate.
        features: Optional parts of the crate to switch on.
    """

    crate: str = ""
    version: str = ""
    path: Path | None = None
    features: tuple[str, ...] = ()


def parse_request(text: str, features: str) -> Request:
    """Read the command line's crate and features.

    Raises:
        UserError: If either isn't valid.
    """
    chosen = tuple(name.strip() for name in features.split(",") if name.strip())
    for name in chosen:
        if not _FEATURE.fullmatch(name):
            raise UserError(f'"{name}" is not a valid feature name.')
    if text.startswith(".") or "/" in text or "\\" in text:
        path = Path(text).resolve()
        if not (path / "Cargo.toml").is_file():
            raise UserError(
                f"There is no Rust crate in {path}. A crate's folder has a file "
                "named Cargo.toml."
            )
        return Request(path=path, features=chosen)
    name, _, version = text.partition("@")
    if not _CRATE_NAME.fullmatch(name):
        raise UserError(
            f'"{name}" is not a valid crate name. For a crate in a local folder, '
            "write its path, such as ./my-crate"
        )
    if "@" in text and not _VERSION.fullmatch(version):
        raise UserError(f'"{version}" is not a valid version. Example: {name}@1.0.0')
    if "@" not in text and Path(name, "Cargo.toml").is_file():
        # Fetching a stranger's crate of the same name would run their code.
        raise UserError(
            f"There is a folder named {name} here. Write ./{name} to use it, or "
            f"{name}@VERSION for the crate on crates.io."
        )
    return Request(name, version, None, chosen)


@dataclass(frozen=True)
class Target:
    """The crate being wrapped, as cargo sees it."""

    name: str
    version: str
    library: str
    package_id: str
    known_features: tuple[str, ...]
    rand_core: str


@dataclass(frozen=True)
class CompileError:
    """One error from the Rust compiler.

    Attributes:
        lines: Lines of the generated file it points at, the likeliest first.
        code: The compiler's code for it, such as ``E0277``.
        message: Its first line.
        rendered: The whole text, for the log.
        elsewhere: Whether it is in another package than the generated one.
    """

    lines: tuple[int, ...]
    code: str
    message: str
    rendered: str
    elsewhere: bool = False


def target_folder(folder: Path) -> Path:
    """Return where cargo puts what it builds for a project."""
    return folder / "target"


@dataclass
class Cargo:
    """A cargo project in a folder of its own.

    Attributes:
        folder: Where the project is.
        env: The environment that ``find_rust`` returned.
        log: What cargo said, for the log file.
        target: Where cargo puts what it builds.
    """

    folder: Path
    env: dict[str, str]
    log: list[str] = field(default_factory=list)
    target: Path = field(init=False)

    def __post_init__(self) -> None:
        """Prepare the environment."""
        self.target = target_folder(self.folder)
        self.env = {
            **self.env,
            "PYO3_PYTHON": sys.executable,
            # A folder shared with other builds could hand us one of their files.
            "CARGO_TARGET_DIR": str(self.target),
        }
        # Building for another system would give a package that can't be imported.
        self.env.pop("CARGO_BUILD_TARGET", None)

    def run(self, args: list[str], **env: str) -> subprocess.CompletedProcess[str]:
        """Run cargo and keep what it says on standard error."""
        result = subprocess.run(
            [find_program("cargo") or "cargo", *args],
            cwd=self.folder,
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
        )
        self.log.append(f"$ cargo {' '.join(args)}\n{result.stderr}")
        return result

    def failure(self, message: str) -> UserError:
        """Return an error for the user, with everything cargo said attached."""
        log = "\n".join(self.log)
        if _DISK_FULL.search(log):
            message = DISK_FULL
        return UserError(message, log)

    def metadata(self) -> Json:
        """Resolve and download the dependencies, and return cargo's description."""
        result = self.run(["metadata", "--format-version", "1"])
        if result.returncode != 0:
            raise self.failure(_explain_resolve_failure(result.stderr))
        found: Json = json.loads(result.stdout)
        return found

    def describe(self, target: Target) -> Path:
        """Have rustdoc describe the crate, and return the JSON file.

        Raises:
            UserError: If the crate doesn't build.
        """
        result = self.run(
            ["rustdoc", "-p", target.package_id, "--lib", "--"]
            + ["-Z", "unstable-options", "--output-format", "json"],
            # Allows that option, and for this crate alone. Others look at this
            # variable and would build differently.
            RUSTC_BOOTSTRAP=target.library,
        )
        if result.returncode != 0:
            raise self.failure(explain_broken_crate(target, result.stderr))
        name = f"{target.library}.json"
        # The second place is for people who set a build target in cargo's config.
        for file in [self.target / "doc" / name, *self.target.glob(f"*/doc/{name}")]:
            if file.is_file():
                return file
        raise self.failure("Rust did not write a description of the crate.")

    def check(self) -> tuple[bool, list[CompileError]]:
        """Compile without building. Returns success, and the errors if not."""
        result = self.run(["check", "--message-format=json"])
        errors = [
            error
            for line in result.stdout.splitlines()
            if line.startswith("{") and (error := _parse_error(json.loads(line)))
        ]
        self.log += [error.rendered for error in errors]
        return result.returncode == 0, errors


def toml_string(text: str) -> str:
    """Quote text for a TOML file, which takes the escapes that JSON uses."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def cargo_toml(request: Request, package: str, target: Target | None = None) -> str:
    """Write the generated project's ``Cargo.toml``.

    Args:
        request: What to wrap.
        package: The import name of the Python package.
        target: The crate, once it is known. Pins its version.
    """
    source = []
    if request.path is not None:
        source.append(f"path = {toml_string(request.path.as_posix())}")
        name = target.name if target else _package_name(request.path)
    else:
        name = request.crate
    source.insert(0, f"package = {toml_string(name)}")
    version = target.version if target else request.version
    if version and request.path is None:
        source.append(f"version = {toml_string('=' + version.split('+')[0])}")
    elif request.path is None:
        source.append('version = "*"')
    if request.features:
        source.append(f"features = [{', '.join(map(toml_string, request.features))}]")
    lines = [
        "[package]",
        f'name = "{package}"',
        'version = "0.0.0"',
        'edition = "2024"',
        "publish = false",
        "",
        "[lib]",
        'name = "_native"',
        'crate-type = ["cdylib"]',
        "",
        "[dependencies]",
        f"pyo3 = {{ {_pyo3()} }}",
        f"target_crate = {{ {', '.join(source)} }}",
    ]
    if target and (random := _random(target.rand_core)):
        feature, extra = random[0], random[1]
        features = f', features = ["{feature}"]' if feature else ""
        lines.append(f'rand_core = {{ version = "={target.rand_core}"{features} }}')
        lines += [f"{name} = {value}" for name, value in extra.items()]
    # Stops cargo from looking for a workspace in the folders above.
    return "\n".join([*lines, "", "[workspace]", ""])


def random_generator(target: Target) -> str:
    """Return the Rust function that makes a random generator, if it can be made."""
    random = _random(target.rand_core)
    return f"fn r2p_rng() -> {random[2]} {{ {random[3]} }}" if random else ""


def find_target(request: Request, metadata: Json) -> Target:
    """Find the wrapped crate in cargo's description of the project.

    Raises:
        UserError: If it is not something that can be wrapped.
    """
    nodes = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    packages = {package["id"]: package for package in metadata["packages"]}
    root = nodes[metadata["resolve"]["root"]]
    direct = {dep["name"]: dep["pkg"] for dep in root["deps"]}
    if "target_crate" not in direct:
        raise UserError(_no_library(request.crate or str(request.path)))
    package = packages[direct["target_crate"]]
    libraries = [
        target for target in package["targets"] if _LIBRARY_KINDS & set(target["kind"])
    ]
    if any("proc-macro" in target["kind"] for target in package["targets"]):
        raise UserError(
            f"{package['name']} extends the Rust compiler. It writes Rust code while "
            "other crates are being built, so there is nothing in it to call from "
            "Python."
        )
    if not libraries:
        raise UserError(_no_library(package["name"]))
    return Target(
        name=package["name"],
        version=package["version"],
        library=libraries[0]["name"],
        package_id=package["id"],
        known_features=tuple(
            sorted(name for name in package["features"] if name != "default")
        ),
        rand_core=_rand_core_version(nodes, packages, package["id"]),
    )


def _rand_core_version(nodes: Json, packages: Json, package_id: str) -> str:
    """Return the version of `rand_core` whose traits the crate's API would use."""
    pending = [package_id]
    for _ in range(2):  # The crate's own dependency, or the one of `rand`.
        dependencies = [dep for node in pending for dep in nodes[node]["deps"]]
        for dependency in dependencies:
            if packages[dependency["pkg"]]["name"] == "rand_core":
                return str(packages[dependency["pkg"]]["version"])
        pending = [
            dep["pkg"] for dep in dependencies if packages[dep["pkg"]]["name"] == "rand"
        ]
    return ""


def _random(version: str) -> tuple[str, dict[str, str], str, str] | None:
    return _RANDOM.get(".".join(version.split(".")[:2]))


def _pyo3() -> str:
    # One wheel then works on every later Python, except the free-threaded ones.
    stable = not sysconfig.get_config_var("Py_GIL_DISABLED")
    features = ', features = ["abi3-py310"]' if stable else ""
    return f'version = "={PYO3_VERSION}"{features}'


def _package_name(path: Path) -> str:
    """Read the name of a local crate, without a TOML parser on Python 3.10."""
    text = (path / "Cargo.toml").read_text(encoding="utf-8")
    section = re.search(r"^\[package\]\s*$(.*?)(^\[|\Z)", text, re.M | re.S)
    name = section and re.search(r"^\s*name\s*=\s*[\"']([^\"']+)", section[1], re.M)
    if not name or not _CRATE_NAME.fullmatch(name[1]):
        raise UserError(
            f"{path / 'Cargo.toml'} doesn't describe a single crate. If it lists "
            "several, pass the folder of one of them."
        )
    return name[1]


def _parse_error(message: Json) -> CompileError | None:
    if message.get("reason") != "compiler-message":
        return None
    detail = message["message"]
    elsewhere = message["target"]["name"] != "_native"
    # Our own errors without a place only count the ones that have one.
    if detail["level"] != "error" or not (detail["spans"] or elsewhere):
        return None
    spans = sorted(detail["spans"], key=lambda span: not span["is_primary"])
    for child in detail["children"]:
        spans += child["spans"]
    return CompileError(
        lines=tuple(filter(None, map(_generated_line, spans))),
        code=(detail["code"] or {}).get("code", ""),
        message=detail["message"],
        rendered=detail["rendered"] or detail["message"],
        elsewhere=elsewhere,
    )


def _generated_line(span: Json | None) -> int:
    """Return the line of our file that a span comes from, or 0."""
    for _ in range(64):  # Macros inside macros. Nothing real nests this deep.
        if span is None:
            return 0
        if span["file_name"].replace("\\", "/") == "src/lib.rs":
            return int(span["line_start"])
        span = (span["expansion"] or {}).get("span")
    return 0


def _no_library(name: str) -> str:
    return (
        f"{name} is a program, not a library. There is nothing in it to call from "
        "Python."
    )


def _explain_resolve_failure(stderr: str) -> str:
    """Say in plain words why cargo couldn't find or combine the crates."""
    if match := re.search(r"no matching package named `([^`]+)` found", stderr):
        return f"There is no crate named {match[1]} on crates.io. Check the spelling."
    if re.search(r"no matching package found", stderr):
        similar = re.search(r"perhaps you meant:\s+(.+)", stderr)
        hint = f" Did you mean {similar[1].strip()}?" if similar else ""
        return f"There is no crate with that name on crates.io.{hint}"
    if match := re.search(r"candidate versions found which didn't match: (.+)", stderr):
        return (
            f"That version doesn't exist. Available: {match[1].strip()}\n"
            "Ask for one of them like this: name@version"
        )
    if match := re.search(r"`(\S+)` with feature `([^`]+)` but", stderr):
        return (
            f'{match[1]} has no feature named "{match[2]}". Its features are listed on '
            f"https://docs.rs/crate/{match[1]}/latest/features"
        )
    if re.search("unable to update registry|[Cc]ould not|failed to download", stderr):
        return "Could not reach crates.io. Check your internet connection."
    return "Rust could not work out which versions of the crate's parts fit together."


def explain_broken_crate(target: Target, stderr: str) -> str:
    """Say in plain words why the crate itself doesn't build."""
    if match := re.search(r"failed to run custom build command for `([^ `]+)", stderr):
        return (
            f"{target.name} can't be built on this computer. One of its parts, "
            f"{match[1]}, usually needs a C library or a tool that isn't installed. "
            "The log says what is missing."
        )
    message = (
        f"{target.name} {target.version} doesn't build on this computer, even before "
        "any Python is involved."
    )
    if target.known_features:
        names = _shortened(target.known_features, 20)
        message += (
            "\nSome crates need one of their optional features switched on with "
            f"--features. This one has: {names}"
        )
    return message


def _shortened(names: Iterable[str], limit: int) -> str:
    names = list(names)
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more
