"""Imports a finished package and compares it with its stub.

Runs as a script in a Python process that can see nothing but the package and the
standard library, so it must not import anything else.
"""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path
from typing import Any


def main(folder: str, package: str) -> list[str]:
    """Import the package and return what doesn't match its stub."""
    sys.path.insert(0, folder)
    root = Path(folder, package)
    for file in sorted(root.rglob("__init__.py")):
        importlib.import_module(".".join(file.parent.relative_to(folder).parts))
    native = importlib.import_module(f"{package}._native")
    stub = ast.parse((root / "_native.pyi").read_text(encoding="utf-8"))
    problems = _compare(package, _names(stub.body), native)
    for node in stub.body:
        if isinstance(node, ast.ClassDef) and hasattr(native, node.name):
            problems += _compare(
                f"{package}.{node.name}", _names(node.body), getattr(native, node.name)
            )
    return problems


def _names(body: list[ast.stmt]) -> set[str]:
    names = set()
    for node in body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _compare(label: str, stubbed: set[str], real: Any) -> list[str]:
    present = {name for name in vars(real) if not name.startswith("_")}
    problems = [
        f"{label}.{name} is in the stub, but not in the module"
        for name in sorted(stubbed)
        if not hasattr(real, name)
    ]
    problems += [
        f"{label}.{name} is in the module, but not in the stub"
        for name in sorted(present - stubbed)
    ]
    return problems


if __name__ == "__main__":
    sys.exit("\n".join(main(*sys.argv[1:])) or 0)
