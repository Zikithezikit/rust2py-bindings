"""Decides how each Rust type crosses into Python and back."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from rust2py_bindings.api import Crate, Item, Json, path_args

# Types nest. Anything deeper than this is not an API a person would call.
MAX_DEPTH = 8

INTEGERS = frozenset(
    f"{sign}{size}" for sign in "iu" for size in ("8", "16", "32", "64", "128", "size")
)
PRIMITIVES = {
    **dict.fromkeys(INTEGERS, "int"),
    "f32": "float",
    "f64": "float",
    "bool": "bool",
    "char": "str",
}

# Stubs import these modules under names that no crate would use.
PATH_ANNOTATION = "str | _os.PathLike[str]"

# Std types that PyO3 converts by itself: Rust path, argument, return value.
_STD_TYPES = {
    ("alloc", "string", "String"): ("String", "str", "str"),
    ("std", "path", "PathBuf"): (
        "std::path::PathBuf",
        PATH_ANNOTATION,
        "_pathlib.Path",
    ),
    ("core", "time", "Duration"): (
        "std::time::Duration",
        "_datetime.timedelta",
        "_datetime.timedelta",
    ),
    ("std", "time", "SystemTime"): (
        "std::time::SystemTime",
        "_datetime.datetime",
        "_datetime.datetime",
    ),
}
# What else Rust wants from a value of the right Python type.
_LIMITS = {
    "std::time::Duration": "not negative",
    "std::time::SystemTime": "with a timezone, from 1970 on",
}
_MAPS = {"HashMap", "BTreeMap"}
_SETS = {"HashSet", "BTreeSet"}

# Generic arguments with an obvious concrete type: (trait, its argument) to Rust.
_BOUNDS = {
    ("AsRef", "str"): "&str",
    ("Into", "String"): "String",
    ("AsRef", "[u8]"): "&[u8]",
    ("Into", "Vec<u8>"): "Vec<u8>",
    ("AsRef", "Path"): "std::path::PathBuf",
    ("Into", "PathBuf"): "std::path::PathBuf",
    ("Into", "f64"): "f64",
    ("ToString", ""): "String",
    ("Display", ""): "String",
}
_OWNED = {"&str": "String", "&[u8]": "Vec<u8>"}
_ANNOTATIONS = {
    "&str": "str",
    "String": "str",
    "&[u8]": "bytes",
    "Vec<u8>": "bytes",
    "std::path::PathBuf": PATH_ANNOTATION,
    "f64": "float",
}
# Python refuses these as keys, also inside a tuple.
_UNHASHABLE = re.compile(r"\b(?:list|dict|set)\[")
_RNG_TRAITS = {"CryptoRng", "CryptoRngCore", "RngCore", "Rng", "RngExt"} | {
    "TryCryptoRng",
    "TryRngCore",
    "TryRng",
}


class Reason(Enum):
    """Why an item is left out, in words a Python user understands."""

    UNSAFE = "Can crash Python if used wrongly"
    ASYNC = "Runs asynchronously, which isn't supported yet"
    GENERIC = "Accepts many possible types, and none could be chosen safely"
    BORROWED = "Holds or returns a view into other data, which Python can't keep safely"
    CHANGES_ARGUMENT = "Changes a value you pass in, and Python wouldn't see the change"
    INNER_REFERENCE = "Gives direct access to the inside of another object"
    CALLBACK = "Needs a function to call back, which isn't supported yet"
    EXTERNAL = "Comes from another crate"
    TYPE = "Uses a type that has no Python counterpart yet"
    COPY = "Needs a copy of a value that can't be copied"
    NEEDS_LEFT_OUT = "Needs a type that was left out"
    THREADS = "Can't be moved between threads, which Python needs"
    NO_WAY_TO_GET_ONE = "Nothing available from Python creates or returns one"
    COMPILER = "Could not be translated safely"


class Unsupported(Exception):
    """Raised when a type can't cross. Carries the reason for the report."""

    def __init__(self, reason: Reason) -> None:
        """Keep the reason."""
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class Value:
    """How one value crosses the boundary.

    Attributes:
        rust: The type in the generated function's signature.
        expr: Turns the incoming value into the outgoing one. ``{}`` marks it.
        python: The annotation for the stub.
        uses: Ids of the crate's own types that are involved.
        hidden: True for an argument that is filled in instead of asked for.
        prepare: A conversion to keep in a variable before ``expr`` borrows from
            it. What a function returns may borrow from its arguments.
    """

    rust: str
    expr: str
    python: str
    uses: frozenset[int] = frozenset()
    hidden: bool = False
    prepare: str = "{}"

    def apply(self, value: str) -> str:
        """Return the conversion applied to a piece of Rust code."""
        return self.expr.replace("{}", value)

    @property
    def expected(self) -> str:
        """What an argument should be, for the message when it's something else."""
        text = re.sub(r"\b_\w+\.", "", self.python)
        limits = [limit for name, limit in _LIMITS.items() if name in self.rust]
        # Only if all its numbers are of one type. Sizes depend on the computer.
        sizes = set(re.findall(r"\b([iu])(8|16|32|64|128|size)\b", self.rust))
        ((sign, bits),) = sizes if len(sizes) == 1 else [("", "")]
        if bits in ("8", "16", "32", "64") and re.search(r"\bint\b", text):
            count = 1 << int(bits)
            low = -count // 2 if sign == "i" else 0
            limits.append(f"{low} to {low + count - 1}")
        return f"{text} ({', '.join(limits)})" if limits else text


@dataclass(frozen=True)
class Scope:
    """What the names in a signature stand for.

    Attributes:
        self_type: The type that ``Self`` means, if there is one.
        generics: The concrete choice for each generic parameter.
        associated: The associated types of the trait impl being read.
        fixed: What an alias fixes the type parameters of its type to.
        module: Where the signature is, to tell apart aliases of the same type.
    """

    self_type: Json | None = None
    generics: Mapping[str, Value] = field(default_factory=dict)
    associated: Mapping[str, Json] = field(default_factory=dict)
    fixed: Mapping[str, Json] = field(default_factory=dict)
    module: tuple[str, ...] = ()


def type_args(path: Json) -> list[Json]:
    """Return the type arguments written after a path, as in ``Vec<T>``."""
    return [arg["type"] for arg in path_args(path) if "type" in arg]


def own_type(item: Item) -> Json:
    """Return the JSON that refers to one of the crate's own types."""
    return {"resolved_path": {"path": item.name, "id": item.id, "args": None}}


def wrapper_name(type_id: int) -> str:
    """Return the name of the Rust struct that wraps one of the crate's types."""
    return f"C{type_id}"


class Mapper:
    """Maps the types in one crate's signatures."""

    def __init__(self, crate: Crate, *, has_rng: bool) -> None:
        """Work out which of the crate's types can become classes.

        Args:
            crate: The crate to map.
            has_rng: Whether the build can supply a random generator.
        """
        self.crate = crate
        self.has_rng = has_rng
        self.classes = {
            item.id: item
            for item in crate.types.values()
            if not item.data["generics"]["params"]
        }
        # What stubs call each class. The caller fills in names that don't clash.
        self.names = {type_id: item.name for type_id, item in self.classes.items()}

    def resolve(self, rust_type: Json, scope: Scope) -> Json:
        """Replace ``Self``, associated types and aliases by what they stand for."""
        for _ in range(MAX_DEPTH):
            kind, data = next(iter(rust_type.items()))
            if kind == "generic" and data == "Self" and scope.self_type is not None:
                rust_type = scope.self_type
            elif kind == "generic" and data in scope.fixed:
                rust_type = scope.fixed[data]
            elif kind == "qualified_path" and data["name"] in scope.associated:
                if data["self_type"] != {"generic": "Self"}:
                    return rust_type
                rust_type = scope.associated[data["name"]]
            elif kind == "resolved_path" and data["id"] not in self.classes:
                found = self._named_by_alias(data, scope) or self._alias(data)
                if found is None:
                    return rust_type
                rust_type = found
            else:
                return rust_type
        raise Unsupported(Reason.TYPE)

    def _named_by_alias(self, path: Json, scope: Scope) -> Json | None:
        """Find the class for ``Other<X>`` if some ``type Name = Other<X>`` exists."""
        matches = [
            item
            for item in self.classes.values()
            if item.origin is not None
            and item.origin["id"] == path["id"]
            and path_args(item.origin) == path_args(path)
        ]
        # Constants in the arguments are only names. They can mean another number
        # in another module, so go by module. The compiler catches a wrong guess.
        near = [item for item in matches if item.module == scope.module]
        for item in near or matches[:1]:
            return own_type(item)
        return None

    def _alias(self, path: Json) -> Json | None:
        entry = self.crate.item(path["id"])
        if entry is None or "type_alias" not in entry["inner"]:
            return None
        alias = entry["inner"]["type_alias"]
        names = [p["name"] for p in alias["generics"]["params"] if "type" in p["kind"]]
        given = type_args(path)
        if len(given) != len(names):
            raise Unsupported(Reason.GENERIC)
        replaced = _substitute(alias["type"], dict(zip(names, given, strict=True)), 0)
        return dict(replaced)

    def argument(self, rust_type: Json, scope: Scope) -> Value:
        """Map a function argument.

        Raises:
            Unsupported: If Python can't supply such a value.
        """
        value = self._argument(rust_type, scope)
        made = value.expr[1:]
        if (
            value.expr.startswith("&")
            and not value.expr.startswith("&mut ")
            and made not in ("{}", "{}.inner")
            and not value.hidden
        ):
            return replace(value, prepare=made, expr="&{}")
        return value

    def _argument(self, rust_type: Json, scope: Scope) -> Value:
        rust_type = self.resolve(rust_type, scope)
        kind, data = next(iter(rust_type.items()))
        if kind == "borrowed_ref":
            return self._reference(data, scope)
        if kind == "generic" and data in scope.generics:
            return scope.generics[data]
        if kind == "impl_trait":
            return self.bound(data, scope)
        if kind == "array":
            return self._array(data, scope, "{}")
        if kind == "resolved_path":
            if data["id"] in self.classes:
                return self._instance(data["id"], "{}.inner.clone()")
            if (value := self._std_argument(data, scope)) is not None:
                return value
        return self.owned(rust_type, scope, argument=True)

    def _std_argument(self, data: Json, scope: Scope) -> Value | None:
        """Map the std types that can hold something only an argument can be."""
        std, args = self._std_path(data), type_args(data)
        if std[0] not in ("alloc", "core") or not args:
            return None
        if std[-1] == "Box":
            return _wrap(self._argument(args[0], scope), "Box::new({})")
        if std[-1] == "Cow":
            return _wrap(self._reference({"type": args[0]}, scope), "({}).into()")
        if std[-1] == "Option":
            return self._optional_argument(args[0], scope)
        if std[-1] == "Vec" and args != [{"primitive": "u8"}]:
            return self._elements(args[0], scope)
        return None

    def _reference(self, data: Json, scope: Scope) -> Value:
        inner = self.resolve(data["type"], scope)
        kind, target = next(iter(inner.items()))
        mutable = data.get("is_mutable", False)
        if kind == "generic" and target in scope.generics:
            value = scope.generics[target]
            return _wrap(value, "&mut {}" if mutable else "&{}")
        if kind in ("impl_trait", "dyn_trait"):
            bounds = target if kind == "impl_trait" else _dyn_bounds(target)
            return _wrap(self.bound(bounds, scope), "&mut {}" if mutable else "&{}")
        if kind == "resolved_path" and target["id"] in self.classes:
            if not mutable:
                return self._instance(target["id"], "&{}.inner")
            name = wrapper_name(target["id"])
            return Value(
                f"PyRefMut<'_, {name}>",
                "&mut {}.inner",
                self.names[target["id"]],
                frozenset([target["id"]]),
            )
        if mutable:
            raise Unsupported(Reason.CHANGES_ARGUMENT)
        if inner == {"primitive": "str"}:
            return Value("&str", "{}", "str")
        if kind == "slice":
            return self._slice(target, scope)
        if kind == "array":
            return self._array(target, scope, "&{}")
        if kind == "resolved_path" and self._std_path(target)[-1] == "Path":
            return Value("std::path::PathBuf", "&{}", PATH_ANNOTATION)
        return _wrap(self.owned(inner, scope, argument=True), "&{}")

    def _slice(self, element: Json, scope: Scope) -> Value:
        if element == {"primitive": "u8"}:
            return Value("&[u8]", "{}", "bytes")
        if _is_str_reference(element):
            expr = "&{}.iter().map(String::as_str).collect::<Vec<_>>()"
            return Value("Vec<String>", expr, "_abc.Sequence[str]")
        inner = self._elements(element, scope)
        return _wrap(inner, "&{}")

    def _elements(self, element: Json, scope: Scope) -> Value:
        """Map a list argument, whose items may be the crate's own types."""
        element = self.resolve(element, scope)
        path = element.get("resolved_path")
        if path is not None and path["id"] in self.classes:
            inner = self._instance(path["id"], "{}.inner.clone()")
            expr = f"{{}}.iter().map(|v| {inner.apply('v')}).collect::<Vec<_>>()"
        else:
            inner = self.owned(element, scope, argument=True)
            expr = _each(inner)
        return Value(
            f"Vec<{inner.rust}>", expr, f"_abc.Sequence[{inner.python}]", inner.uses
        )

    def _array(self, data: Json, scope: Scope, expr: str) -> Value:
        # The length is left to inference: it may be a constant we can't name.
        if data["type"] == {"primitive": "u8"}:
            made = "r2p_bytes({}, stringify!({}))?"
            return Value("&[u8]", expr.replace("{}", made), "bytes")
        inner = self.owned(data["type"], scope, argument=True)
        made = f"r2p_array({_each(inner)}, stringify!({{}}))?"
        return Value(
            f"Vec<{inner.rust}>",
            expr.replace("{}", made),
            f"_abc.Sequence[{inner.python}]",
        )

    def _optional_argument(self, inner_type: Json, scope: Scope) -> Value:
        inner = self._argument(inner_type, scope)
        # Whatever it keeps in a variable, in here it has to happen in one go.
        whole = inner.expr.replace("{}", inner.prepare)
        inner = replace(inner, expr=whole, prepare="{}")
        if inner.hidden or "?" in inner.expr:
            raise Unsupported(Reason.TYPE)
        if "&mut" in inner.expr:
            raise Unsupported(Reason.CHANGES_ARGUMENT)
        prepare, expr = "{}", "{}"
        borrow = ".as_deref()" if self._is_view(inner_type, scope) else ".as_ref()"
        if inner.expr == "&{}":
            expr = "{}" + borrow
        elif inner.expr == "&{}.inner":
            expr = "{}.as_ref().map(|v| &v.inner)"
        elif inner.expr.startswith("&"):
            made = inner.expr[1:].replace("{}", "v")
            # A list of `&str` borrows from the list of `String` it is made of.
            source = "{}.as_ref()" if "String::as_str" in made else "{}"
            prepare, expr = f"{source}.map(|v| {made})", "{}" + borrow
        elif inner.uses:
            expr = f"{{}}.as_ref().map(|v| {inner.apply('v')})"
        else:
            expr = _inside_option(inner)
        return Value(
            f"Option<{inner.rust}>",
            expr,
            f"{inner.python} | None",
            inner.uses,
            prepare=prepare,
        )

    def _is_view(self, rust_type: Json, scope: Scope) -> bool:
        """Return whether a type is ``&[T]`` or ``&Path``, and not ``&Vec<T>``."""
        reference = self.resolve(rust_type, scope).get("borrowed_ref")
        target = self.resolve(reference["type"], scope) if reference else {}
        path = target.get("resolved_path")
        return "slice" in target or (
            path is not None and self._std_path(path)[-1] == "Path"
        )

    def instance(self, type_id: int) -> Value:
        """Map a returned value of one of the crate's own types."""
        name = wrapper_name(type_id)
        return Value(
            name,
            f"{name} {{ inner: {{}} }}",
            self.names[type_id],
            frozenset([type_id]),
        )

    def _instance(self, type_id: int, expr: str) -> Value:
        name = wrapper_name(type_id)
        return Value(
            f"PyRef<'_, {name}>", expr, self.names[type_id], frozenset([type_id])
        )

    def owned(self, rust_type: Json, scope: Scope, *, argument: bool) -> Value:
        """Map a type that PyO3 converts on its own, however deeply nested.

        Args:
            rust_type: The type.
            scope: What its names stand for.
            argument: Whether it goes into Rust. Only changes the annotation.
        """
        return self._owned(rust_type, scope, argument, 0)

    def _owned(self, rust_type: Json, scope: Scope, arg: bool, depth: int) -> Value:
        if depth > MAX_DEPTH:
            raise Unsupported(Reason.TYPE)
        rust_type = self.resolve(rust_type, scope)
        kind, data = next(iter(rust_type.items()))
        if arg and data == "f32":
            return Value("R2pF32", "{}.0", "float")
        if kind == "primitive" and data in PRIMITIVES:
            return Value(data, "{}", PRIMITIVES[data])
        if kind == "generic" and data in scope.generics:
            value = scope.generics[data]
            rust = _OWNED.get(value.rust, value.rust)
            if value.hidden or value.uses or rust not in _ANNOTATIONS:
                raise Unsupported(Reason.GENERIC)
            return Value(rust, "{}", _ANNOTATIONS[rust])
        if kind == "tuple":
            parts = [self._owned(part, scope, arg, depth + 1) for part in data]
            return _tuple(parts) if parts else Value("()", "{}", "None")
        if kind == "resolved_path":
            return self._owned_path(data, scope, arg, depth)
        raise Unsupported(_reason(kind, data))

    def _owned_path(self, data: Json, scope: Scope, arg: bool, depth: int) -> Value:
        std = self._std_path(data)
        if std in _STD_TYPES:
            rust, taken, given = _STD_TYPES[std]
            return Value(rust, "{}", taken if arg else given)
        if std[0] not in ("alloc", "core", "std") or std[-1] not in (
            {"Vec", "Option"} | _MAPS | _SETS
        ):
            raise Unsupported(self._path_reason(data))
        given_types = type_args(data)
        # A custom hasher or allocator would be one argument more.
        if len(given_types) != (2 if std[-1] in _MAPS else 1):
            raise Unsupported(Reason.TYPE)
        parts = [self._owned(part, scope, arg, depth + 1) for part in given_types]
        inner = ", ".join(part.rust for part in parts)
        names = [part.python for part in parts]
        if not arg and std[-1] in _MAPS | _SETS and _UNHASHABLE.search(names[0]):
            raise Unsupported(Reason.TYPE)
        if std[-1] == "Option":
            expr = _inside_option(parts[0])
            return Value(f"Option<{inner}>", expr, f"{names[0]} | None")
        if std[-1] == "Vec":
            if inner == "u8":
                return Value("Vec<u8>", "{}", "bytes")
            container = "_abc.Sequence" if arg else "list"
            return Value(f"Vec<{inner}>", _each(parts[0]), f"{container}[{names[0]}]")
        rust = f"std::collections::{std[-1]}<{inner}>"
        if std[-1] in _SETS:
            return Value(rust, "{}", f"set[{names[0]}]")
        expr = "{}"
        if parts[1].expr != "{}":
            expr = f"{{}}.into_iter().map(|(k, v)| (k, {parts[1].apply('v')}))"
            expr += f".collect::<std::collections::{std[-1]}<_, _>>()"
        return Value(rust, expr, f"dict[{names[0]}, {names[1]}]")

    def result(self, rust_type: Json, scope: Scope) -> Value:
        """Map a returned value. ``Result`` is the caller's business.

        Raises:
            Unsupported: If Python can't hold such a value.
        """
        return self._result(rust_type, scope, 0)

    def _result(self, rust_type: Json, scope: Scope, depth: int) -> Value:
        if depth > MAX_DEPTH:
            raise Unsupported(Reason.TYPE)
        rust_type = self.resolve(rust_type, scope)
        kind, data = next(iter(rust_type.items()))
        if kind == "borrowed_ref":
            if data["is_mutable"]:
                raise Unsupported(Reason.INNER_REFERENCE)
            return self._borrowed_result(data["type"], scope, depth)
        if kind == "array":
            if data["type"] == {"primitive": "u8"}:
                return Value("Vec<u8>", "{}.to_vec()", "bytes")
            return self._list(data["type"], scope, depth)
        if kind == "tuple" and data:
            return _tuple([self._result(part, scope, depth + 1) for part in data])
        if kind == "resolved_path":
            if data["id"] in self.classes:
                return self.instance(data["id"])
            if (value := self._std_result(data, scope, depth)) is not None:
                return value
        return self.owned(rust_type, scope, argument=False)

    def _std_result(self, data: Json, scope: Scope, depth: int) -> Value | None:
        """Map the std types that can hold something only a result can be."""
        std, args = self._std_path(data), type_args(data)
        if std == ("core", "cmp", "Ordering"):
            return Value("i8", "{} as i8", "int")  # -1, 0 or 1
        if std[0] not in ("alloc", "core") or not args:
            return None
        if std[-1] == "Cow":
            inner = self._borrowed_result(args[0], scope, depth)
            return Value(inner.rust, "{}.into_owned()", inner.python)
        if std[-1] == "Box":
            return _wrap_input(self._result(args[0], scope, depth + 1), "(*{})")
        if std[-1] == "Option":
            inner = self._result(args[0], scope, depth + 1)
            return Value(
                f"Option<{inner.rust}>",
                f"{{}}.map(|v| {inner.apply('v')})",
                f"{inner.python} | None",
                inner.uses,
            )
        if std[-1] == "Vec" and args != [{"primitive": "u8"}]:
            return self._list(args[0], scope, depth)
        return None

    def _borrowed_result(self, target: Json, scope: Scope, depth: int) -> Value:
        target = self.resolve(target, scope)
        kind, data = next(iter(target.items()))
        if target == {"primitive": "str"}:
            return Value("String", "{}.to_string()", "str")
        if kind == "slice":
            if data == {"primitive": "u8"}:
                return Value("Vec<u8>", "{}.to_vec()", "bytes")
            return _wrap_input(self._list(data, scope, depth), "{}.to_vec()")
        if kind == "resolved_path" and self._std_path(data)[-1] == "Path":
            return Value("std::path::PathBuf", "{}.to_path_buf()", "_pathlib.Path")
        return _wrap_input(self._result(target, scope, depth + 1), "{}.clone()")

    def _list(self, element: Json, scope: Scope, depth: int) -> Value:
        inner = self._result(element, scope, depth + 1)
        return Value(
            f"Vec<{inner.rust}>",
            f"{{}}.into_iter().map(|v| {inner.apply('v')}).collect::<Vec<_>>()",
            f"list[{inner.python}]",
            inner.uses,
        )

    def generics(self, declared: Json, scope: Scope) -> dict[str, Value]:
        """Choose a concrete type for each generic parameter.

        Raises:
            Unsupported: If a parameter has no obvious choice.
        """
        bounds: dict[str, list[Any]] = {}
        for param in declared["params"]:
            if "const" in param["kind"]:
                raise Unsupported(Reason.GENERIC)
            if "type" in param["kind"]:
                bounds[param["name"]] = list(param["kind"]["type"]["bounds"])
        for where in declared["where_predicates"]:
            predicate = where.get("bound_predicate")
            if predicate and predicate["type"].get("generic") in bounds:
                bounds[predicate["type"]["generic"]].extend(predicate["bounds"])
        chosen: dict[str, Value] = {}
        # An iterator's items can be generic too, so plain parameters go first.
        for name in sorted(bounds, key=lambda name: _is_iterator(bounds[name])):
            known = replace(scope, generics=chosen)
            chosen[name] = self.bound(bounds[name], known)
        return chosen

    def bound(self, bounds: list[Json], scope: Scope) -> Value:
        """Choose the concrete type for an argument that only names traits.

        Raises:
            Unsupported: If there is no obvious choice.
        """
        for entry in bounds:
            if "trait_bound" in entry:
                value = self._bound(entry["trait_bound"]["trait"], scope)
                if value is not None:
                    return value
        raise Unsupported(Reason.GENERIC)

    def _bound(self, trait: Json, scope: Scope) -> Value | None:
        name = trait["path"].split("::")[-1]
        if name in ("Fn", "FnMut", "FnOnce"):
            raise Unsupported(Reason.CALLBACK)
        origin = self.crate.origin(trait["id"])
        if name in _RNG_TRAITS and origin in ("rand_core", "rand"):
            if not self.has_rng:
                raise Unsupported(Reason.GENERIC)
            return Value("", "r2p_rng()", "", hidden=True)
        if trait["id"] in self.crate.traits:
            rust = self._implementor(self.crate.traits[trait["id"]])
        elif origin not in ("core", "alloc", "std"):
            return None
        elif name in ("IntoIterator", "Iterator"):
            return self._iterator(trait, name, scope)
        else:
            args = type_args(trait)
            rust = _BOUNDS.get((name, _plain(args[0]) if args else ""), "")
        return Value(rust, "{}", _ANNOTATIONS[rust]) if rust else None

    def _implementor(self, trait: Item) -> str:
        """Return a text type that has one of the crate's own traits, if any."""
        found = [impl["for"] for impl in self.crate.implementations(trait)]
        if any(_is_str_reference(rust_type) for rust_type in found):
            return "&str"
        names = [_plain(rust_type) for rust_type in found]
        if any(
            "borrowed_ref" in rust_type
            and _plain(rust_type["borrowed_ref"]["type"]) == "[u8]"
            for rust_type in found
        ):
            return "&[u8]"
        return next((name for name in ("String", "Vec<u8>") if name in names), "")

    def _iterator(self, trait: Json, name: str, scope: Scope) -> Value:
        angle = (trait.get("args") or {}).get("angle_bracketed") or {}
        for constraint in angle.get("constraints", []):
            item = constraint["binding"].get("equality", {}).get("type")
            if constraint["name"] != "Item" or item is None:
                continue
            if _is_str_reference(item):
                expr = "{}.iter().map(String::as_str)"
                return Value("Vec<String>", expr, "_abc.Iterable[str]")
            inner = self.owned(item, scope, argument=True)
            expr = _each(inner) + (".into_iter()" if name == "Iterator" else "")
            return Value(f"Vec<{inner.rust}>", expr, f"_abc.Sequence[{inner.python}]")
        raise Unsupported(Reason.GENERIC)

    def _std_path(self, path: Json) -> tuple[str, ...]:
        """Return where a type is defined, reduced to crate, module and name."""
        entry = self.crate.paths.get(str(path["id"]))
        if entry is None or len(entry["path"]) < 2:
            return ("", "")
        full = entry["path"]
        return (full[0], *full[1:]) if len(full) <= 3 else (full[0], full[1], full[-1])

    def _path_reason(self, path: Json) -> Reason:
        known = self.crate.types.get(path["id"])
        if known is None:
            return Reason.TYPE
        params = known.data["generics"]["params"]
        if not params:
            return Reason.TYPE
        borrowed = any("lifetime" in param["kind"] for param in params)
        return Reason.BORROWED if borrowed else Reason.GENERIC


def _each(item: Value) -> str:
    """Return the conversion of a list of such items."""
    if item.expr == "{}":
        return "{}"
    return f"{{}}.into_iter().map(|v| {item.apply('v')}).collect::<Vec<_>>()"


def _inside_option(value: Value) -> str:
    return "{}" if value.expr == "{}" else f"{{}}.map(|v| {value.apply('v')})"


def _tuple(values: list[Value]) -> Value:
    expr = "{}"
    if any(value.expr != "{}" for value in values):
        made = "".join(f"{value.apply(f't.{i}')}, " for i, value in enumerate(values))
        expr = f"{{ let t = {{}}; ({made}) }}"
    return Value(
        "(" + "".join(f"{value.rust}, " for value in values) + ")",
        expr,
        f"tuple[{', '.join(value.python for value in values)}]",
        frozenset().union(*(value.uses for value in values)),
    )


def _wrap(value: Value, outer: str) -> Value:
    """Apply an expression to a value after its own conversion."""
    if value.expr.startswith("&"):
        return value
    return replace(value, expr=outer.replace("{}", value.expr))


def _wrap_input(value: Value, first: str) -> Value:
    """Apply an expression to a value before its own conversion."""
    return replace(value, expr=value.apply(first))


def _substitute(rust_type: Any, names: Mapping[str, Json], depth: int) -> Any:
    if depth > 4 * MAX_DEPTH:
        raise Unsupported(Reason.TYPE)
    if isinstance(rust_type, list):
        return [_substitute(part, names, depth + 1) for part in rust_type]
    if not isinstance(rust_type, dict):
        return rust_type
    if set(rust_type) == {"generic"} and rust_type["generic"] in names:
        return names[rust_type["generic"]]
    return {key: _substitute(part, names, depth + 1) for key, part in rust_type.items()}


def _is_str_reference(rust_type: Json) -> bool:
    reference = rust_type.get("borrowed_ref")
    return (
        reference is not None
        and not reference["is_mutable"]
        and bool(reference["type"] == {"primitive": "str"})
    )


def _is_iterator(bounds: list[Json]) -> bool:
    names = (b["trait_bound"]["trait"]["path"] for b in bounds if "trait_bound" in b)
    return any(name.split("::")[-1] in ("IntoIterator", "Iterator") for name in names)


def _dyn_bounds(data: Json) -> list[Json]:
    return [{"trait_bound": {"trait": entry["trait"]}} for entry in data["traits"]]


def _plain(rust_type: Json) -> str:
    """Write a simple type the way the table of bounds spells it."""
    kind, data = next(iter(rust_type.items()))
    if kind == "primitive":
        return str(data)
    if kind == "slice" and data == {"primitive": "u8"}:
        return "[u8]"
    if kind == "resolved_path":
        name = str(data["path"]).split("::")[-1]
        if name == "Vec" and type_args(data) == [{"primitive": "u8"}]:
            return "Vec<u8>"
        return name
    return "?"


def _reason(kind: str, data: Any) -> Reason:
    if kind == "borrowed_ref":
        return Reason.BORROWED
    if kind in ("generic", "impl_trait", "qualified_path"):
        return Reason.GENERIC
    if kind == "function_pointer":
        return Reason.CALLBACK
    if kind == "raw_pointer":
        return Reason.UNSAFE
    return Reason.TYPE
