"""Writes names, strings and documentation into generated files safely."""

from __future__ import annotations

import keyword
import re

_RUST_KEYWORDS = frozenset(
    "abstract as async await become box break const continue do dyn else enum extern "
    "false final fn for gen if impl in let loop macro match mod move mut override "
    "priv pub ref return static struct trait true try type typeof unsafe unsized use "
    "virtual where while yield".split()
)


def python_name(name: str) -> str:
    """Return a Rust name in a form Python accepts."""
    return f"{name}_" if keyword.iskeyword(name) else name


def rust_name(name: str) -> str:
    """Return a name in a form Rust accepts, even if it is a keyword there."""
    return f"r#{name}" if name in _RUST_KEYWORDS else name


def rust_string(text: str) -> str:
    """Quote text as a Rust string literal, on one line."""
    quoted = []
    for char in text:
        if char in ('"', "\\"):
            quoted.append("\\" + char)
        elif char.isprintable():
            quoted.append(char)
        elif not 0xD800 <= ord(char) <= 0xDFFF:
            quoted.append(f"\\u{{{ord(char):x}}}")
    return '"' + "".join(quoted) + '"'


def clean_docs(docs: str) -> str:
    """Drop what only helps in Rust: code samples, their headings, link targets."""
    docs = docs.replace("\0", "")
    docs = re.sub(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", "", docs, flags=re.M | re.S)
    docs = re.sub(r"^#+ Examples?[ \t]*$", "", docs, flags=re.M | re.I)
    docs = re.sub(r"\[(`[^`\]]+`)\](\([^)\s]*\)|\[[^\]]*\])?", r"\1", docs)
    docs = re.sub(r"^\[[^\]]+\]:.*$", "", docs, flags=re.M)
    return re.sub(r"\n{3,}", "\n\n", docs).strip()


def rust_docs(docs: str) -> str:
    """Return docs as a Rust attribute, which PyO3 turns into ``__doc__``."""
    text = clean_docs(docs)
    return f"#[doc = {rust_string(text)}] " if text else ""


def docstring(docs: str) -> list[str]:
    """Return docs as the lines of a Python docstring, or nothing."""
    text = "".join(c for c in clean_docs(docs) if c.isprintable() or c == "\n")
    if not text:
        return []
    text = text.replace("\\", "\\\\").replace('"', '\\"')
    lines = [line.rstrip() for line in text.split("\n")]
    if len(lines) == 1:
        return [f'"""{lines[0]}"""']
    return [f'"""{lines[0]}', *lines[1:], '"""']


def indent(lines: list[str]) -> list[str]:
    """Indent lines by one level, leaving blank ones blank."""
    return [f"    {line}" if line else line for line in lines]
