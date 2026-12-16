"""Wraps real crates from crates.io and uses them. Slow, so run it by name:

    pytest -m crates

Each crate must end in a package that gives known answers, or in a clear message.
"""

import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from rust2py_bindings import package as packaging
from rust2py_bindings.cli import main

pytestmark = pytest.mark.crates

# Pinned, so that a red run means we broke something and not that a crate changed.
WORKING = {
    "semver@1.0.28": """
        v = m.Version.parse("1.2.3-rc.1")
        assert (v.major, str(v)) == (1, "1.2.3-rc.1")
        assert v < m.Version(1, 2, 3) and hash(v) == hash(m.Version.parse(str(v)))
        assert m.VersionReq.parse("^1.2").matches(m.Version(1, 9, 0))
        error = raises(m.RustError, m.Version.parse, "one")
        assert error.kind is None and isinstance(error.error, m.Error)
    """,
    "strsim@0.11.1": """
        assert m.levenshtein("kitten", "sitting") == 3
        assert m.jaro("same", "same") == 1.0
    """,
    "roman@0.2.2": """
        assert m.to(1994) == "MCMXCIV" and m.from_("MCMXCIV") == 1994
        assert m.from_("nope") is None
    """,
    "crc32fast@1.5.6": """
        assert m.hash(b"123456789") == 0xCBF43926
        h = m.Hasher(); h.update(b"1234"); h.update(b"56789")
        assert h.finalize() == 0xCBF43926
    """,
    "hex@0.4.3": """
        assert m.encode(b"\\x00\\xff") == "00ff" and m.decode(b"00ff") == b"\\x00\\xff"
        error = raises(m.RustError, m.decode, b"0g")
        assert error.kind == "InvalidHexCharacter"
        assert isinstance(error.error, m.FromHexError) and error.__cause__ is None
    """,
    "humantime@2.4.0": """
        import datetime
        assert m.parse_duration("2h 5m") == datetime.timedelta(minutes=125)
        assert str(m.format_duration(datetime.timedelta(minutes=125))) == "2h 5m"
        assert raises(m.RustError, m.parse_duration, "2 parsecs").kind == "UnknownUnit"
        error = raises(ValueError, m.format_duration, datetime.timedelta(-1))
        assert "timedelta (not negative)" in str(error)
    """,
    "rust_decimal@1.43.0": """
        a, b = m.Decimal.from_str("0.1"), m.Decimal.from_str("0.2")
        assert str(a.checked_add(b)) == "0.3" and a < b
        assert a.checked_div(m.Decimal.from_str("0")) is None
    """,
    "regex@1.13.2": """
        assert m.Regex("a+").is_match("caat") and m.escape("a.b") == r"a\\.b"
        assert m.Regex("(?P<y>[0-9]+)").replace_all("in 1999", "<$y>") == "in <1999>"
        assert m.bytes.Regex("a").is_match(b"cat")
        assert raises(m.RustError, m.Regex, "(").kind == "Syntax"
    """,
    "url@2.5.9": """
        u = m.Url.parse("https://user@example.com:8080/a?b#c")
        assert (u.scheme(), u.port(), u.path()) == ("https", 8080, "/a")
        assert str(u.join("/z")) == "https://user@example.com:8080/z"
    """,
    "uuid@1.29.3": """
        text = "67e55044-10b1-426f-9247-bb680e5fe0c8"
        u = m.Uuid.parse_str(text)
        assert str(u) == text and m.Uuid.from_slice(u.into_bytes()) == u
        assert m.Uuid.nil().is_nil()
    """,
    "chrono@0.4.46": """
        d = m.NaiveDate.from_ymd_opt(2024, 2, 29)
        assert str(d.succ_opt()) == "2024-03-01"
        assert m.NaiveDate.from_ymd_opt(2023, 2, 29) is None
        raises(m.RustPanic, m.NaiveDate.from_ymd, 2023, 2, 29)
    """,
    "num-bigint@0.5.1": """
        assert str(m.BigInt.from_str("2").pow(200)) == str(2**200)
    """,
    "blake3@1.8.9": """
        assert str(m.hash(b"")).startswith("af1349b9")
    """,
    "glob@0.3.4": """
        assert m.Pattern("*.py").matches("a.py")
        assert not m.Pattern("*.py").matches("a.rs")
    """,
    "unicode-width@0.2.3": """
        assert m.width("ab") == 2 and m.width("\\u30b3") == 2
    """,
    "textwrap@0.16.4": """
        assert m.dedent("  a\\n  b") == "a\\nb"
    """,
    "jiff@1.1.1": """
        d = m.civil.Date.from_str("2024-02-29")
        assert str(d.tomorrow()) == "2024-03-01"
    """,
    "zstd@0.13.3": """
        data = b"rust" * 1000
        packed = m.bulk.compress(data, 3)
        assert len(packed) < 100 and m.bulk.decompress(packed, 4000) == data
    """,
    "fips203@0.5.0": """
        k = m.ml_kem_768
        public, secret = k.KG.try_keygen()
        shared, sealed = k.EncapsKey.try_from_bytes(public.into_bytes()).try_encaps()
        assert secret.try_decaps(sealed) == shared
        assert len(sealed.into_bytes()) == k.CT_LEN == 1088
        raises(ValueError, k.EncapsKey.try_from_bytes, b"short")
    """,
}

FAILING = {
    "sha2@0.11.3": "Nothing in sha2",
    "tokio@1.54.2": "Nothing in tokio",
    "ripgrep@15.1.0": "is a program, not a library",
    "serde_derive@1.0.228": "extends the Rust compiler",
    "pqc_kyber@0.7.1": "doesn't build on this computer",
    "no-such-crate-r2p": "There is no crate named",
}

_PRELUDE = """
def raises(kind, call, *args):
    try:
        call(*args)
    except kind as error:
        assert isinstance(error, Exception) and str(error)
        return error
    else:
        raise AssertionError("did not raise")
"""


@pytest.fixture(autouse=True)
def _elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the wheel in a temporary folder instead of installing it."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(packaging, "can_install", lambda: False)


@pytest.mark.parametrize("crate", WORKING)
def test_working(
    crate: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([crate, "--why"]) == 0, capsys.readouterr().err
    output = capsys.readouterr().out
    (wheel,) = tmp_path.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(tmp_path / "site")
    (package,) = (p.name for p in (tmp_path / "site").iterdir() if p.suffix == "")

    code = "\n".join(line.strip() for line in WORKING[crate].splitlines())
    script = f"import {package} as m\n{_PRELUDE}\n{code}"
    env = {**os.environ, "PYTHONPATH": str(tmp_path / "site")}
    run = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True
    )
    assert run.returncode == 0, run.stderr

    checked = subprocess.run(
        [sys.executable, "-m", "mypy", "--strict", str(tmp_path / "site" / package)],
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stdout
    _report(crate, output)


@pytest.mark.parametrize("crate", FAILING)
def test_failing(crate: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([crate]) == 1
    assert FAILING[crate] in capsys.readouterr().err


def _report(crate: str, output: str) -> None:
    """Add a row to the table that GitHub shows with the run."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path is None:
        return
    kept = sum(int(n) for n in re.findall(r"(\d+) (?:functions?|methods?)\b", output))
    left = len(re.findall(r"^    \S", output, re.M))
    with Path(path).open("a", encoding="utf-8") as file:
        if file.tell() == 0:
            file.write("| Crate | Functions and methods | Left out | Covered |\n")
            file.write("|---|---|---|---|\n")
        share = 100 * kept // (kept + left)
        file.write(f"| {crate} | {kept} | {left} | {share}% |\n")
