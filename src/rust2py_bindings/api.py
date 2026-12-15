"""Reads a crate's public API from the JSON that rustdoc writes."""

from __future__ import annotations

import json
import re
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rust2py_bindings.errors import UserError

FORMAT_VERSION = 61

# A crate can't have more items than this and still be wrapped in sensible time.
MAX_ITEMS = 200_000

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

Json = dict[str, Any]


@dataclass(frozen=True)
class Item:
    """A public item and the shortest path that reaches it.

    Attributes:
        id: The item's id in the rustdoc JSON.
        name: Its name at that path.
        module: The public modules leading to it, outermost first.
        docs: Its documentation, or an empty string.
        data: The kind-specific part of the JSON.
        origin: For ``type Name = Other<X>``, the JSON path of ``Other<X>``.
        fixed: What the alias fixes the type parameters of ``Other`` to.
    """

    id: int
    name: str
    module: tuple[str, ...]
    docs: str
    data: Json
    origin: Json | None = None
    fixed: Mapping[str, Json] = field(default_factory=dict)

    @property
    def path(self) -> str:
        """The Rust path to use in generated code."""
        return "::".join(["::target_crate", *self.module, self.name])


@dataclass
class Crate:
    """Everything public in one crate."""

    docs: str
    index: dict[str, Json]
    paths: dict[str, Json]
    types: dict[int, Item] = field(default_factory=dict)
    traits: dict[int, Item] = field(default_factory=dict)
    functions: list[Item] = field(default_factory=list)
    constants: list[Item] = field(default_factory=list)
    external: list[str] = field(default_factory=list)
    aliases: list[Item] = field(default_factory=list)
    alias_impls: dict[int, list[Json]] = field(default_factory=dict)

    def item(self, item_id: int | None) -> Json | None:
        """Return an item of the crate by id, or None if it isn't described."""
        return self.index.get(str(item_id))

    def origin(self, item_id: int) -> str:
        """Return the name of the crate an item is defined in."""
        entry = self.paths.get(str(item_id))
        return str(entry["path"][0]) if entry and entry["path"] else ""

    def implementations(self, trait: Item) -> Iterator[Json]:
        """Yield the impl blocks of one of the crate's own traits."""
        for entry in filter(None, map(self.item, trait.data["implementations"])):
            yield entry["inner"]["impl"]

    def impls(self, item: Item) -> Iterator[tuple[Json, dict[str, Json]]]:
        """Yield the hand-written and derived impl blocks of a type.

        Each comes with what its type parameters stand for, for this type.
        """
        for impl in self.alias_impls.get(item.id, []):
            yield impl, {}
        for impl_id in item.data["impls"]:
            entry = self.item(impl_id)
            if entry is None:
                continue
            impl = entry["inner"]["impl"]
            if impl["is_synthetic"] or impl["blanket_impl"] is not None:
                continue
            if item.origin is None:
                yield impl, {}
            elif (fixed := _match(impl["for"], item.origin)) is not None:
                yield impl, fixed


def is_identifier(name: str | None) -> bool:
    """Return whether a name can be written into generated code as it is."""
    return name is not None and _IDENTIFIER.fullmatch(name) is not None


def read_crate(path: Path) -> Crate:
    """Load a rustdoc JSON file.

    Args:
        path: The file that rustdoc wrote.

    Raises:
        UserError: If the file is in a format this release can't read.
    """
    document = json.loads(path.read_text(encoding="utf-8"))
    if document["format_version"] != FORMAT_VERSION:
        raise UserError(
            "Your Rust version describes crates in a format this release can't read. "
            "Update with: pip install -U rust2py-bindings"
        )
    index = document["index"]
    if len(index) > MAX_ITEMS:
        raise UserError("This crate is too large to wrap.")
    root = index[str(document["root"])]
    crate = Crate(root["docs"] or "", index, document["paths"])
    _collect(crate, document["root"])
    for alias in crate.aliases:
        _add_alias(crate, alias)
    _find_alias_impls(crate)
    return crate


def _collect(crate: Crate, root: int) -> None:
    # Breadth first, so each item is first seen at its shortest path.
    queue: deque[tuple[int, tuple[str, ...]]] = deque([(root, ())])
    seen = {root}
    while queue:
        module_id, path = queue.popleft()
        module = crate.item(module_id)
        assert module is not None
        for child in _children(crate, module["inner"]["module"]["items"]):
            entry, name = child
            if entry["id"] in seen:
                continue
            seen.add(entry["id"])
            if "module" in entry["inner"]:
                queue.append((entry["id"], (*path, name)))
            else:
                _add(crate, entry, name, path)


def _children(crate: Crate, item_ids: list[int]) -> Iterator[tuple[Json, str]]:
    """Yield the public items of a module, looking through its `pub use` lines."""
    pending = deque(item_ids)
    globs: set[int] = set()
    while pending:
        entry = crate.item(pending.popleft())
        if entry is None or entry["visibility"] != "public":
            continue
        name = entry["name"]
        use = entry["inner"].get("use")
        if use is not None:
            entry, name = crate.item(use["id"]), use["name"]
            if entry is None or entry["crate_id"] != 0:
                if not use["is_glob"]:
                    crate.external.append(name)
                continue
            if use["is_glob"]:
                inner = entry["inner"].get("module")
                if inner is not None and entry["id"] not in globs:
                    globs.add(entry["id"])
                    pending.extend(inner["items"])
                continue
        if is_identifier(name):
            yield entry, name


def _add(crate: Crate, entry: Json, name: str, module: tuple[str, ...]) -> None:
    kind, data = next(iter(entry["inner"].items()))
    item = Item(entry["id"], name, module, entry["docs"] or "", data)
    if kind in ("struct", "enum"):
        crate.types[item.id] = item
    elif kind == "trait":
        crate.traits[item.id] = item
    elif kind == "function":
        crate.functions.append(item)
    elif kind == "constant":
        crate.constants.append(item)
    elif kind == "type_alias":
        crate.aliases.append(item)


def path_args(path: Json) -> list[Json]:
    """Return everything written between the angle brackets of a path."""
    angle = (path.get("args") or {}).get("angle_bracketed") or {}
    found: list[Json] = angle.get("args", [])
    return found


def _add_alias(crate: Crate, alias: Item) -> None:
    """Treat ``type Name = Other<X>`` as a type, as it leaves nothing open."""
    path = alias.data["type"].get("resolved_path")
    entry = crate.item(path["id"]) if path else None
    if path is None or entry is None or alias.data["generics"]["params"]:
        return
    kind, data = next(iter(entry["inner"].items()))
    if kind not in ("struct", "enum"):
        return
    if path["id"] in crate.types and not data["generics"]["params"]:
        return  # Only another name for a class there already is.
    params, args = data["generics"]["params"], path_args(path)
    if len(params) != len(args) or any("lifetime" in p["kind"] for p in params):
        return
    crate.types[alias.id] = Item(
        id=alias.id,
        name=alias.name,
        module=alias.module,
        docs=alias.docs or entry["docs"] or "",
        data={**data, "generics": {"params": [], "where_predicates": []}},
        origin=path,
        fixed={
            param["name"]: arg["type"]
            for param, arg in zip(params, args, strict=True)
            if "type" in arg
        },
    )


def _find_alias_impls(crate: Crate) -> None:
    """Find ``impl Name``, which rustdoc doesn't list with the type itself."""
    for entry in crate.index.values():
        impl = entry["inner"].get("impl")
        path = impl["for"].get("resolved_path") if impl else None
        if path is None or path["id"] not in crate.types:
            continue
        if crate.types[path["id"]].origin is not None:
            crate.alias_impls.setdefault(path["id"], []).append(impl)


def _match(pattern: Json, path: Json) -> dict[str, Json] | None:
    """Fit the type an impl block is for to a concrete type.

    Returns:
        What each type parameter stands for, or None if the block is for another
        type. Constants are left for the compiler to judge.
    """
    given = path_args(pattern.get("resolved_path") or {})
    wanted = path_args(path)
    if len(given) != len(wanted):
        return None
    fixed: dict[str, Json] = {}
    for ours, theirs in zip(given, wanted, strict=True):
        if "type" not in ours or "type" not in theirs:
            continue
        name = ours["type"].get("generic")
        if name is None:
            if ours["type"] != theirs["type"]:
                return None
        elif fixed.setdefault(name, theirs["type"]) != theirs["type"]:
            return None
    return fixed
