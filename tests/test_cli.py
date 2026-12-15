"""The command line, project mode and messages. Nothing here needs a network."""

import errno
import io
import os
import re
import stat
import sys
from pathlib import Path

import pytest

from rust2py_bindings import cli, generate, import_check, package, project
from rust2py_bindings.errors import UserError
from rust2py_bindings.project import Request, Target, parse_request

SHAPES = Path(__file__).parent / "fixtures" / "shapes"


def target(**changes: object) -> Target:
    values: dict[str, object] = {
        "name": "demo",
        "version": "1.2.3",
        "library": "demo",
        "package_id": "demo",
        "known_features": (),
        "rand_core": "",
    }
    return Target(**{**values, **changes})  # type: ignore[arg-type]


def test_crate_argument() -> None:
    assert parse_request("ml-kem", "") == Request("ml-kem")
    assert parse_request("a@1.2.0-rc.1", "x, y") == Request(
        "a", "1.2.0-rc.1", None, ("x", "y")
    )
    assert parse_request(str(SHAPES), "").path == SHAPES


@pytest.mark.parametrize(
    ("crate", "features", "message"),
    [
        ('a"\n[patch]', "", "not a valid crate name"),
        ("", "", "not a valid crate name"),
        ("--config", "", "not a valid crate name"),
        ("a@", "", "not a valid version"),
        ('a@1"', "", "not a valid version"),
        ("a@latest", "", "not a valid version"),
        ("a", 'x"]', "not a valid feature name"),
        ("./nowhere", "", "There is no Rust crate in"),
    ],
)
def test_bad_arguments(crate: str, features: str, message: str) -> None:
    with pytest.raises(UserError, match=message):
        parse_request(crate, features)


def test_a_folder_is_never_mistaken_for_a_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "semver").mkdir()
    (tmp_path / "semver" / "Cargo.toml").touch()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(UserError, match=r"Write \./semver to use it"):
        parse_request("semver", "")
    assert parse_request("semver@1.0.0", "").version == "1.0.0"


def test_toml_survives_odd_paths() -> None:
    tomllib = pytest.importorskip("tomllib")
    path = Path('/home/josé/"quoted" \U0001f600\x7f/crate')
    text = project.cargo_toml(Request(path=path), "pkg", target())
    assert (
        tomllib.loads(text)["dependencies"]["target_crate"]["path"] == path.as_posix()
    )


@pytest.mark.parametrize(
    ("rust", "python"),
    [
        ("1.2.3", "1.2.3"),
        ("1.2.3-alpha.1", "1.2.3a1"),
        ("1.2.3-beta", "1.2.3b0"),
        ("1.2.3-rc.10+build.5", "1.2.3rc10"),
        ("2.0.16+zstd.1.5", "2.0.16"),
        ("1.0.0-nightly", "1.0.0.dev0"),
    ],
)
def test_versions(rust: str, python: str) -> None:
    assert package.python_version(rust) == python


@pytest.mark.parametrize(
    ("stderr", "message"),
    [
        ("error: no matching package named `x` found", "no crate named x"),
        ("candidate versions found which didn't match: 0.3.0-rc.1", "0.3.0-rc.1"),
        (
            "depends on `x` with feature `y` but `x` does not",
            'x has no feature named "y"',
        ),
        ("unable to update registry `crates-io`", "Check your internet"),
        ("something new", "fit together"),
    ],
)
def test_cargo_errors_in_plain_words(stderr: str, message: str) -> None:
    assert message in project._explain_resolve_failure(stderr)


def test_a_full_disk_is_named() -> None:
    cargo = project.Cargo(Path(), {})
    cargo.log.append("error: No space left on device (os error 28)")
    assert str(cargo.failure("Something else")) == project.DISK_FULL


def test_project_keeps_the_users_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "My-Shapes"
    assert cli.main([str(SHAPES), "--project", str(folder)]) == 0
    init = folder / "python" / "my_shapes" / "__init__.py"
    manifest = folder / "Cargo.toml"
    path = re.search(r'path = "(.+?)"', manifest.read_text(encoding="utf-8"))
    # Relative, unless it is on another drive, where that is impossible.
    assert path is not None
    assert os.path.isabs(path[1]) == (folder.drive != SHAPES.drive)
    assert (folder / path[1]).resolve() == SHAPES

    mine = [init, manifest, folder / "pyproject.toml", folder / ".gitignore"]
    for file in mine:
        file.write_text(file.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
    source = folder / "src" / "lib.rs"
    source.write_text(f"// {generate.MARKER}\nold", encoding="utf-8")
    (init.parent / "extra.py").write_text("mine = 1\n", encoding="utf-8")
    capsys.readouterr()

    args = [str(SHAPES), "--project", str(folder), "--features", "extra"]
    assert cli.main(args) == 0
    assert all(f.read_text(encoding="utf-8").endswith("# mine\n") for f in mine)
    assert (init.parent / "extra.py").exists()
    assert "::target_crate::extra" in source.read_text(encoding="utf-8")
    # It can't add the feature to a file that isn't its own, so it must say so.
    assert 'features = ["extra"]' in capsys.readouterr().out


@pytest.mark.parametrize(
    ("file", "text"),
    [("src/lib.rs", "fn mine() {}"), ("Cargo.toml", ""), ("python", "")],
)
def test_project_refuses_other_folders(tmp_path: Path, file: str, text: str) -> None:
    path = tmp_path / file
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    with pytest.raises(UserError, match="another folder|new folder"):
        package.Project(tmp_path)
    assert path.read_text() == text


@pytest.mark.parametrize("name", ["json", "1st", "a+b", "日本"])
def test_project_name_must_be_importable(tmp_path: Path, name: str) -> None:
    with pytest.raises(UserError, match="folder's name"):
        package.Project(tmp_path / name)


def test_unexpected_errors_leave_a_log(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: object) -> None:
        raise KeyError("surprise")

    monkeypatch.setattr(cli, "find_rust", broken)
    assert cli.main(["semver"]) == cli.EXIT_BUG
    output = capsys.readouterr().err
    assert "Traceback" not in output
    log = Path(output.split("Log: ")[1].strip())
    assert "surprise" in log.read_text(encoding="utf-8")
    log.unlink()


@pytest.mark.parametrize(
    ("error", "code"),
    [(KeyboardInterrupt(), 130), (OSError(errno.ENOSPC, "full"), 1)],
)
def test_other_ways_to_stop(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, code: int
) -> None:
    def stop(*_: object) -> None:
        raise error

    monkeypatch.setattr(cli, "find_rust", stop)
    assert cli.main(["semver"]) == code


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux shares /tmp")
def test_builds_where_nobody_else_can_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    (tmp_path / "rust2py-bindings").mkdir()
    (tmp_path / "rust2py-bindings").chmod(0o777)
    folder = cli._private_folder()
    assert folder is not None and folder.parent == tmp_path
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700

    (tmp_path / "file").touch()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file"))
    with pytest.raises(UserError, match="XDG_CACHE_HOME"):
        cli._private_folder()


def test_names_a_terminal_cannot_show(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr(sys, "stderr", stream)
    assert cli.main(["日本"]) == 1


def test_import_names() -> None:
    assert cli.import_name("num-bigint") == "num_bigint_rs"
    assert cli.import_name("foo-rs") == "foo_rs"


def test_import_check_notices_differences(tmp_path: Path) -> None:
    folder = tmp_path / "fake_package_r2p"
    folder.mkdir()
    (folder / "__init__.py").touch()
    (folder / "_native.py").write_text("class A:\n    x = 1\nextra = 1\n")
    (folder / "_native.pyi").write_text("class A:\n    y: int\ndef gone() -> None: ...")
    problems = import_check.main(str(tmp_path), "fake_package_r2p")
    assert [problem.split(" is ")[0].split(".", 1)[1] for problem in problems] == [
        "gone",
        "extra",
        "A.y",
        "A.x",
    ]
