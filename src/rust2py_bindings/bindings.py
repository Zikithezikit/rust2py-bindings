"""Turns a crate's public items into bindings, one for each thing Python can use."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Literal

from rust2py_bindings.api import Crate, Item, Json, is_identifier
from rust2py_bindings.mapping import (
    Mapper,
    Reason,
    Scope,
    Unsupported,
    Value,
    own_type,
    type_args,
    wrapper_name,
)
from rust2py_bindings.text import (
    docstring,
    indent,
    python_name,
    rust_docs,
    rust_name,
    rust_string,
)

Kind = Literal["class", "function", "method", "value", "look"]

# Names that every generated module has already.
RESERVED = ("RustError", "RustPanic")

# How generated code makes the object behind an error. The group is its class.
ERROR_OBJECT = re.compile(r"r2p_object\(r2p_py, C(\d+) \{ inner: r2p_e \}\)")
# The documentation of an item, which may say anything, as the generated code has it.
_DOCS = re.compile(r'#\[doc = "(?:[^"\\]|\\.)*"\]')
# Types that can't be asked what is behind them: they may hold borrowed data.
_NOT_STATIC = re.compile(
    r'"(lifetime|borrowed_ref|generic|impl_trait|qualified_path|dyn_trait'
    r'|raw_pointer)":'
)
# If a crate gives them all the same method, the first gets the plain name.
_TEXT_TYPES: dict[str, Json] = {
    "str": {"primitive": "str"},
    "char": {"primitive": "char"},
    "[u8]": {"slice": {"primitive": "u8"}},
}
_COMPARED = ("lt", "le", "gt", "ge")


@dataclass(frozen=True)
class Binding:
    """One thing that Python gets, or loses if it doesn't compile.

    Attributes:
        key: Its name in reports, such as ``Regex.find``. Unique.
        kind: What it is, for counting.
        rust: The generated code, on a single line so errors point back here.
        stub: The matching lines of the stub.
        owner: Id of the class it belongs to.
        name: The name in the native module, for classes, functions and values.
        module: Where the generated Python puts it.
        public_name: The name there.
        takes: Ids of the classes it needs an instance of, besides its owner.
        gives: Ids of the classes it returns.
        static: Whether it can be used without already having an instance.
        needs: Key of a binding that this one can't be without.
    """

    key: str
    kind: Kind
    rust: str
    stub: tuple[str, ...]
    owner: int | None = None
    name: str = ""
    module: tuple[str, ...] = ()
    public_name: str = ""
    takes: frozenset[int] = frozenset()
    gives: frozenset[int] = frozenset()
    static: bool = False
    needs: str | None = None

    @cached_property
    def raises(self) -> frozenset[int]:
        """Ids of the classes whose objects come with its errors."""
        return frozenset(map(int, ERROR_OBJECT.findall(_DOCS.sub("", self.rust))))

    @property
    def is_useful(self) -> bool:
        """Whether this is a reason to use the package, and not just plumbing."""
        if self.kind == "method":
            return not self.key.endswith(".new")
        return self.kind == "function" or self.stub[:1] == ("@property",)


@dataclass
class Plan:
    """Everything to generate, and what was left out.

    Attributes:
        bindings: What to generate.
        skipped: What can't be generated, and why.
        errors: Ids of types that Rust functions fail with.
    """

    bindings: list[Binding] = field(default_factory=list)
    skipped: dict[str, Reason] = field(default_factory=dict)
    errors: set[int] = field(default_factory=set)


# The name of the argument that gives a wrapper access to Python.
_PY = "r2p_py: Python<'_>"


def _give(value: Value, made: str, py: str = "r2p_py") -> str:
    """Return the code that hands a value to Python, as a ``PyResult``."""
    return f"r2p_out::<{value.rust}>({py}, {value.apply(made)})"


def _take(name: str, value: Value, python: str) -> tuple[str, str]:
    """Return an argument's declaration, and the code that reads it."""
    optional = value.rust.startswith("Option<")
    read, given = "r2p_in", "&Bound<'_, PyAny>"
    if optional:
        read, given = "r2p_maybe_in", f"Option<{given}>"
    mutable = "mut " if value.rust.startswith("PyRefMut") else ""
    return (
        f"{name}: {given}",
        f"let {mutable}{name}: {value.rust} = "
        f"{read}({name}, {rust_string(python)}, {rust_string(value.expected)})?; "
        + _prepare(name, value),
    )


def _prepare(name: str, value: Value) -> str:
    """Return code that keeps what an argument is made into, if it is borrowed."""
    if value.prepare == "{}":
        return ""
    return f"let {name} = {value.prepare.replace('{}', name)}; "


@dataclass(frozen=True)
class _Call:
    """A signature, mapped.

    The receiver is ``slf`` when the method returns the object it was called on.
    The body is complete statements, and ``made`` the Rust value they end with.
    """

    arguments: tuple[tuple[str, Value], ...]
    result: Value
    body: str
    made: str = ""
    receiver: Literal["", "&self", "&mut self", "slf"] = ""

    @property
    def takes(self) -> frozenset[int]:
        return frozenset().union(*(value.uses for _, value in self.arguments))

    @property
    def required(self) -> int:
        """How many leading arguments have no default."""
        count = len(self.arguments)
        while count and self.arguments[count - 1][1].rust.startswith("Option<"):
            count -= 1
        return count

    def signature(self) -> str:
        """Return the attribute that gives Python the names and defaults."""
        names = [
            rust_name(python_name(name)) + ("" if i < self.required else " = None")
            for i, (name, _) in enumerate(self.arguments)
        ]
        return f"#[pyo3(signature = ({', '.join(names)}))]"

    def function(self, name: str, *, constructs: bool = False) -> str:
        """Return the wrapper function itself.

        Args:
            name: What to call it.
            constructs: Whether it's a constructor, which returns the bare class.
        """
        taken = [
            _take(rust_name(python_name(argument)), value, python_name(argument))
            for argument, value in self.arguments
        ]
        arguments = [declared for declared, _ in taken]
        body = "".join(read for _, read in taken) + self.body
        if self.receiver == "slf":
            arguments.insert(0, "mut slf: PyRefMut<'py, Self>")
            return (
                f"fn {name}<'py>({', '.join(arguments)}) "
                f"-> PyResult<{self.result.rust}> "
                f"{{ r2p_guard(|| {{ {body} }})?; Ok(slf) }}"
            )
        arguments.insert(0, _PY)
        if self.receiver:
            arguments.insert(0, self.receiver)
        # PyO3 makes () an empty tuple, unless the function itself returns it.
        if constructs or self.result.rust == "()":
            output, body = self.result.rust, f"{body}Ok({self.result.apply(self.made)})"
        else:
            output, body = "Py<PyAny>", body + _give(self.result, self.made)
        return (
            f"fn {name}({', '.join(arguments)}) -> PyResult<{output}> "
            f"{{ r2p_guard(|| {{ {body} }}) }}"
        )

    def stub(self, name: str, docs: str, first: str = "") -> tuple[str, ...]:
        """Return the stub, where ``first`` is ``self``, ``cls`` or nothing."""
        arguments = [first] if first else []
        arguments += [
            f"{python_name(argument)}: {value.python}"
            f"{'' if i < self.required else ' = None'}"
            for i, (argument, value) in enumerate(self.arguments)
        ]
        head = f"def {name}({', '.join(arguments)}) -> {self.result.python}:"
        body = indent(docstring(docs))
        return (head, *body) if body else (f"{head} ...",)


def make_plan(crate: Crate, package: str, *, has_rng: bool) -> Plan:
    """Map every public item of a crate.

    Args:
        crate: The crate to wrap.
        package: The import name of the Python package.
        has_rng: Whether the build can supply a random generator.
    """
    return _Planner(crate, package, has_rng).run()


class _Planner:
    def __init__(self, crate: Crate, package: str, has_rng: bool) -> None:
        self.crate = crate
        self.package = package
        self.mapper = Mapper(crate, has_rng=has_rng)
        self.plan = Plan()
        self.names = set(RESERVED)
        self.keys: set[str] = set()

    def run(self) -> Plan:
        origins = {item.origin["id"] for item in self._types() if item.origin}
        for item in self._types():
            if item.id in self.mapper.classes:
                self.mapper.names[item.id] = self._native_name(item)
            elif item.id not in origins:
                params = item.data["generics"]["params"]
                borrowed = any("lifetime" in param["kind"] for param in params)
                self._skip(
                    _label(item), Reason.BORROWED if borrowed else Reason.GENERIC
                )
        for item in self.mapper.classes.values():
            self._class(item)
        for item in self.crate.functions:
            scope = Scope(module=item.module)
            self._function(item, _label(item), item.path, scope, str(item.id))
        for rust, rust_type in _TEXT_TYPES.items():
            self._extensions(rust, rust_type)
        # By now it is known which types the crate reports as errors.
        for item in self._types():
            self._look(item)
        for item in self.crate.constants:
            self._constant(item)
        for name in self.crate.external:
            self._skip(name, Reason.EXTERNAL)
        return self.plan

    def _types(self) -> Iterable[Item]:
        return self.crate.types.values()

    def _native_name(self, item: Item) -> str:
        """Return a name that is free in the native module, which is flat."""
        name = python_name(item.name)
        for part in reversed(item.module):
            if name not in self.names:
                break
            name = f"{part}_{name}"
        while name in self.names:
            name += "_"
        self.names.add(name)
        return name

    def _skip(self, key: str, reason: Reason) -> None:
        if key not in self.keys:
            self.plan.skipped.setdefault(key, reason)

    def _add(self, binding: Binding) -> None:
        if binding.key in self.keys:
            return
        self.keys.add(binding.key)
        self.plan.skipped.pop(binding.key, None)
        self.plan.bindings.append(binding)

    # Classes

    def _class(self, item: Item) -> None:
        wrapper = wrapper_name(item.id)
        module = ".".join([self.package, *item.module])
        self._add(
            Binding(
                key=_label(item),
                kind="class",
                rust=f"{rust_docs(item.docs)}#[pyclass(name = "
                f"{rust_string(python_name(item.name))}, "
                f"module = {rust_string(module)})] "
                f"pub struct {wrapper} {{ inner: {item.path} }}",
                stub=tuple(docstring(item.docs)),
                owner=item.id,
                name=self.mapper.names[item.id],
                module=item.module,
                public_name=python_name(item.name),
            )
        )
        if "variants" in item.data:
            self._variants(item)
        traits = []
        for impl, fixed in self.crate.impls(item):
            scope = Scope(own_type(item), fixed=fixed, module=item.module)
            if impl["trait"] is not None:
                traits.append((impl, scope))
                continue
            for entry in filter(None, map(self.crate.item, impl["items"])):
                if entry["visibility"] == "public":
                    self._member(item, entry, scope)
        self._fields(item)
        # Inherent methods win over trait methods, as they do in Rust.
        for impl, scope in traits:
            trait = self.crate.traits.get(impl["trait"]["id"])
            if trait is not None and not trait.data["generics"]["params"]:
                for entry, inner in self._implemented(trait, impl, scope):
                    self._member(item, entry, inner, trait.path)
        self._special_methods(item, traits)
        self._constructor(item, traits)

    def _implemented(
        self, trait: Item, impl: Json, scope: Scope
    ) -> Iterator[tuple[Json, Scope]]:
        """Yield what a trait gives to the type of an impl block."""
        own = {
            entry["name"]: entry
            for entry in filter(None, map(self.crate.item, impl["items"]))
        }
        associated = {
            name: entry["inner"]["assoc_type"]["type"]
            for name, entry in own.items()
            if "assoc_type" in entry["inner"] and entry["inner"]["assoc_type"]["type"]
        }
        scope = replace(scope, associated=associated)
        for entry in filter(None, map(self.crate.item, trait.data["items"])):
            # The impl block has the real types, the trait usually has the docs.
            found = own.get(entry["name"], entry)
            yield {**found, "docs": found["docs"] or entry["docs"]}, scope

    def _member(self, item: Item, entry: Json, scope: Scope, trait: str = "") -> None:
        name = entry["name"]
        if not is_identifier(name):
            return
        target = f"<{item.path}{f' as {trait}' if trait else ''}>::{rust_name(name)}"
        if "assoc_const" in entry["inner"]:
            self._class_constant(item, entry, target, scope)
        elif "function" in entry["inner"]:
            self._method(item, entry, target, scope)

    def _method(self, item: Item, entry: Json, target: str, scope: Scope) -> None:
        name, docs, item_id = entry["name"], entry["docs"] or "", entry["id"]
        key = f"{_label(item)}.{name}"
        try:
            call = self._call(entry["inner"]["function"], target, scope, item.id)
        except Unsupported as error:
            self._skip(key, error.reason)
            return
        if (
            name == "new"
            and not call.receiver
            and call.result.rust == wrapper_name(item.id)
        ):
            self._add_constructor(item, call, docs)
            return
        python = python_name(name)
        static = not call.receiver
        self._add(
            Binding(
                key=key,
                kind="method",
                rust=f"{rust_docs(docs)}{'#[staticmethod] ' if static else ''}"
                f"#[pyo3(name = {rust_string(python)})] {call.signature()} "
                f"{call.function(f'm{item_id}')}",
                stub=("@staticmethod", *call.stub(python, docs))
                if static
                else call.stub(python, docs, "self"),
                owner=item.id,
                takes=call.takes,
                gives=call.result.uses,
                static=static,
            )
        )

    def _add_constructor(self, item: Item, call: _Call, docs: str) -> None:
        self._add(
            Binding(
                key=f"{_label(item)}.new",
                kind="method",
                rust=f"{rust_docs(docs)}#[new] {call.signature()} "
                f"{call.function(f'n{item.id}', constructs=True)}",
                stub=call.stub("__new__", docs, "cls"),
                owner=item.id,
                takes=call.takes,
                gives=frozenset([item.id]),
                static=True,
            )
        )

    def _constructor(self, item: Item, traits: list[tuple[Json, Scope]]) -> None:
        """Give a type without ``new`` the most natural constructor it allows."""
        if f"{_label(item)}.new" in self.keys or "variants" in item.data:
            return
        kind = item.data["kind"]
        made = item.path if kind == "unit" else None
        if any(self._is_std(impl, "Default") for impl, _ in traits):
            made = f"<{item.path} as Default>::default()"
        fields = kind.get("plain") if isinstance(kind, dict) else None
        if fields and fields["fields"] and not fields["has_stripped_fields"]:
            try:
                call = self._construct(item, fields["fields"], item.path, named=True)
                self._add_constructor(item, call, "")
                return
            except Unsupported:
                pass  # Fall back to the default value, if there is one.
        if made is not None:
            result = self.mapper.instance(item.id)
            self._add_constructor(item, _Call((), result, "", made), "")

    def _construct(
        self, item: Item, ids: list[int], made: str, *, named: bool
    ) -> _Call:
        """Map building a struct or an enum variant out of its fields."""
        scope, arguments, given = _own_scope(item), [], []
        for position, field_id in enumerate(ids):
            entry = self.crate.item(field_id)
            if entry is None or (named and not is_identifier(entry["name"])):
                raise Unsupported(Reason.TYPE)
            name = entry["name"] if named else f"value{position or ''}"
            value = self.mapper.argument(entry["inner"]["struct_field"], scope)
            arguments.append((name, value))
            passed = value.apply(rust_name(python_name(name)))
            given.append(f"{rust_name(name)}: {passed}" if named else passed)
        inner = ", ".join(given)
        made = f"{made} {{ {inner} }}" if named else f"{made}({inner})"
        result = self.mapper.instance(item.id)
        return _Call(tuple(arguments), result, "", made)

    def _variants(self, item: Item) -> None:
        wrapper = self.mapper.instance(item.id)
        for variant in filter(None, map(self.crate.item, item.data["variants"])):
            name, kind = variant["name"], variant["inner"]["variant"]["kind"]
            if not is_identifier(name):
                continue
            key, python = f"{_label(item)}.{name}", python_name(name)
            made, item_id = f"{item.path}::{rust_name(name)}", variant["id"]
            if kind == "plain":
                self._add_class_value(item, key, python, item_id, wrapper, made)
                continue
            shape, data = next(iter(kind.items()))
            ids = data if shape == "tuple" else data["fields"]
            hidden = None in ids or (shape == "struct" and data["has_stripped_fields"])
            try:
                if hidden:
                    raise Unsupported(Reason.TYPE)
                call = self._construct(item, ids, made, named=shape == "struct")
            except Unsupported as error:
                self._skip(key, error.reason)
                continue
            self._add(
                Binding(
                    key=key,
                    kind="method",
                    rust=f"#[staticmethod] #[pyo3(name = {rust_string(python)})] "
                    f"{call.signature()} {call.function(f'v{item_id}')}",
                    stub=("@staticmethod", *call.stub(python, variant["docs"] or "")),
                    owner=item.id,
                    takes=call.takes,
                    gives=frozenset([item.id]),
                    static=True,
                )
            )

    def _class_constant(
        self, item: Item, entry: Json, target: str, scope: Scope
    ) -> None:
        name = entry["name"]
        key = f"{_label(item)}.{name}"
        try:
            value = self.mapper.result(entry["inner"]["assoc_const"]["type"], scope)
        except Unsupported as error:
            self._skip(key, error.reason)
            return
        # Python builds these together with the class. Another class could need
        # this one first, and that never ends well.
        if value.uses <= {item.id}:
            self._add_class_value(
                item, key, python_name(name), entry["id"], value, target
            )

    def _add_class_value(
        self, item: Item, key: str, python: str, item_id: int, value: Value, made: str
    ) -> None:
        self._add(
            Binding(
                key=key,
                kind="value",
                rust=f"#[classattr] #[pyo3(name = {rust_string(python)})] "
                f"fn a{item_id}({_PY}) -> PyResult<Py<PyAny>> "
                f"{{ r2p_guard(|| {_give(value, made)}) }}",
                stub=(f"{python}: _typing.ClassVar[{value.python}]",),
                owner=item.id,
                gives=value.uses,
                static=True,
            )
        )

    def _fields(self, item: Item) -> None:
        kind = item.data.get("kind")
        if not isinstance(kind, dict) or "plain" not in kind:
            return
        for entry in filter(None, map(self.crate.item, kind["plain"]["fields"])):
            name = entry["name"]
            key = f"{_label(item)}.{name}"
            if entry["visibility"] != "public" or not is_identifier(name):
                continue
            if key in self.keys:
                continue  # A method of the same name is the better choice.
            rust_type = entry["inner"]["struct_field"]
            try:
                value = self.mapper.result(_borrowed(rust_type), _own_scope(item))
            except Unsupported as error:
                self._skip(key, error.reason)
                continue
            self._getter(item, entry, key, value)
            self._setter(item, entry, key, rust_type)

    def _getter(self, item: Item, entry: Json, key: str, value: Value) -> None:
        python, docs = python_name(entry["name"]), entry["docs"] or ""
        place = f"(&self.inner.{rust_name(entry['name'])})"
        self._add(
            Binding(
                key=key,
                kind="value",
                rust=f"{rust_docs(docs)}#[getter({rust_name(python)})] "
                f"fn g{entry['id']}(&self, {_PY}) -> PyResult<Py<PyAny>> "
                f"{{ r2p_guard(|| {_give(value, place)}) }}",
                stub=(
                    "@property",
                    f"def {python}(self) -> {value.python}:",
                    *indent(docstring(docs) or ["..."]),
                ),
                owner=item.id,
                gives=value.uses,
            )
        )

    def _setter(self, item: Item, entry: Json, key: str, rust_type: Json) -> None:
        try:
            value = self.mapper.argument(rust_type, _own_scope(item))
        except Unsupported:
            return  # It can still be read, which is worth keeping.
        python = python_name(entry["name"])
        place, name = f"self.inner.{rust_name(entry['name'])}", rust_name(python)
        # A setter always gets a value, also when it's None.
        read = f"let {name}: {value.rust} = r2p_in({name}, "
        read += f"{rust_string(python)}, {rust_string(value.expected)})?; "
        read += _prepare(name, value)
        self._add(
            Binding(
                key=f"{key} (assignment)",
                kind="value",
                rust=f"#[setter({rust_name(python)})] "
                f"fn s{entry['id']}(&mut self, {name}: &Bound<'_, PyAny>) "
                f"-> PyResult<()> {{ r2p_guard(|| {{ {read}"
                f"{place} = {value.apply(name)}; Ok(()) }}) }}",
                stub=(
                    f"@{python}.setter",
                    f"def {python}(self, value: {value.python}) -> None: ...",
                ),
                owner=item.id,
                takes=value.uses,
                needs=key,
            )
        )

    # What Python calls special methods

    def _is_std(self, impl: Json, name: str) -> bool:
        """Return whether an impl block is for one of Rust's own traits."""
        trait = impl["trait"]
        return (
            trait["path"].split("::")[-1] == name
            and self.crate.origin(trait["id"]) in ("core", "std", "alloc")
            # `PartialEq<str>` and the like compare with something else.
            and all(
                arg in ({"generic": "Self"}, impl["for"]) for arg in type_args(trait)
            )
        )

    def _special_methods(self, item: Item, impls: list[tuple[Json, Scope]]) -> None:
        has = {
            name: any(self._is_std(impl, name) for impl, _ in impls)
            for name in ("Display", "Debug", "PartialEq", "PartialOrd", "Hash", "Eq")
        }
        if has["Display"]:
            self._text_method(item, "__str__", "{}")
        if has["Debug"]:
            self._text_method(item, "__repr__", "{:?}")
        if has["PartialEq"]:
            hashable = has["Hash"] and has["Eq"]
            self._comparison(item, ordered=has["PartialOrd"], hashable=hashable)
            if hashable:
                self._special(
                    item,
                    "__hash__",
                    "fn __hash__(&self) -> PyResult<u64> "
                    "{ r2p_guard(|| Ok(r2p_hash(&self.inner))) }",
                    "def __hash__(self) -> int: ...",
                )
        for impl, scope in impls:
            if self._is_std(impl, "Iterator"):
                self._iterator(item, impl, scope)
            elif self._is_std(impl, "FromStr"):
                self._from_str(item, impl, scope)

    def _special(self, item: Item, name: str, rust: str, *stub: str) -> None:
        self._add(Binding(f"{_label(item)}.{name}", "value", rust, stub, owner=item.id))

    def _text_method(self, item: Item, name: str, template: str) -> None:
        self._special(
            item,
            name,
            f"fn {name}(&self) -> PyResult<String> "
            f'{{ r2p_guard(|| Ok(format!("{template}", self.inner))) }}',
            f"def {name}(self) -> str: ...",
        )

    def _comparison(self, item: Item, *, ordered: bool, hashable: bool) -> None:
        wrapper = wrapper_name(item.id)
        stub = ["def __eq__(self, other: object) -> bool: ..."]
        if not hashable:
            stub.append("__hash__: _typing.ClassVar[None]  # type: ignore[assignment]")
        if ordered:
            name = self.mapper.names[item.id]
            stub += [
                f"def __{op}__(self, other: {name}) -> bool: ..." for op in _COMPARED
            ]
        compare = "r2p_order" if ordered else "r2p_equal"
        self._special(
            item,
            "__eq__",
            "fn __richcmp__(&self, other: &Bound<'_, PyAny>, op: CompareOp) "
            "-> PyResult<Py<PyAny>> { let py = other.py(); "
            f"let Ok(other) = other.cast::<{wrapper}>() "
            "else { return Ok(py.NotImplemented()) }; "
            "let other = other.try_borrow()?; "
            f"let same = r2p_guard(|| Ok({compare}(&self.inner, &other.inner, op)))?; "
            "Ok(match same { None => py.NotImplemented(), "
            "Some(same) => PyBool::new(py, same).to_owned().into_any().unbind() }) }",
            *stub,
        )

    def _associated(self, impl: Json, name: str) -> Json:
        """Return an associated type of an impl block, such as ``Item``."""
        for entry in filter(None, map(self.crate.item, impl["items"])):
            if entry["name"] == name:
                found: Json = entry["inner"]["assoc_type"]["type"]
                return found
        raise Unsupported(Reason.TYPE)

    def _iterator(self, item: Item, impl: Json, scope: Scope) -> None:
        key = f"{_label(item)}.__next__"
        try:
            element = _borrowed(self._associated(impl, "Item"))
            value = self.mapper.result(element, scope)
        except Unsupported as error:
            self._skip(key, error.reason)
            return
        self._add(
            Binding(
                key=key,
                kind="value",
                rust="fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> { slf } "
                f"fn __next__(&mut self, {_PY}) -> PyResult<Option<Py<PyAny>>> "
                "{ r2p_guard(|| Iterator::next(&mut self.inner)"
                f".map(|v| {_give(value, '(&v)')}).transpose()) }}",
                stub=(
                    f"def __iter__(self) -> {self.mapper.names[item.id]}: ...",
                    f"def __next__(self) -> {value.python}: ...",
                ),
                owner=item.id,
                gives=value.uses,
            )
        )

    def _from_str(self, item: Item, impl: Json, scope: Scope) -> None:
        try:
            failure = self._failure(self._associated(impl, "Err"), scope)
        except Unsupported:
            failure = _map_error(None, "(None, None)")
        result = self.mapper.instance(item.id)
        made = f"<{item.path} as std::str::FromStr>::from_str(text){failure}?"
        call = _Call((("text", Value("&str", "{}", "str")),), result, "", made)
        self._add(
            Binding(
                key=f"{_label(item)}.from_str",
                kind="method",
                rust=f"#[staticmethod] {call.signature()} {call.function('from_str')}",
                stub=("@staticmethod", *call.stub("from_str", "")),
                owner=item.id,
                gives=frozenset([item.id]),
                static=True,
            )
        )

    # Functions and constants

    def _function(
        self, item: Item, label: str, target: str, scope: Scope, suffix: str
    ) -> None:
        if label in self.keys:
            return
        try:
            call = self._call(item.data, target, scope, None)
        except Unsupported as error:
            self._skip(label, error.reason)
            return
        name = self._native_name(item)
        # Not just `f16` or `f32`, which are types in Rust.
        function = f"fn_{suffix}"
        self._add(
            Binding(
                key=label,
                kind="function",
                rust=f"{rust_docs(item.docs)}#[pyfunction] "
                f"#[pyo3(name = {rust_string(name)})] {call.signature()} "
                f"{call.function(function)} "
                f"fn add_{function}(m: &Bound<'_, PyModule>) -> PyResult<()> "
                f"{{ m.add_function(wrap_pyfunction!({function}, m)?) }}",
                stub=call.stub(name, item.docs),
                name=name,
                module=item.module,
                public_name=python_name(item.name),
                takes=call.takes,
                gives=call.result.uses,
                static=True,
            )
        )

    def _extensions(self, rust: str, rust_type: Json) -> None:
        """Turn methods that traits add to Rust's text types into functions."""
        for trait in self.crate.traits.values():
            if trait.data["generics"]["params"]:
                continue
            scope = Scope(rust_type, module=trait.module)
            for impl in self.crate.implementations(trait):
                if impl["for"] == rust_type and not impl["generics"]["params"]:
                    for method, inner in self._implemented(trait, impl, scope):
                        self._extension(trait, method, inner, rust)

    def _extension(self, trait: Item, entry: Json, scope: Scope, rust: str) -> None:
        name = entry["name"]
        if not is_identifier(name) or "function" not in entry["inner"]:
            return
        suffix = "bytes" if rust == "[u8]" else rust
        target = f"<{rust} as {trait.path}>::{rust_name(name)}"
        label = ".".join([*trait.module, name])
        if label in self.keys:
            name, label = f"{name}_{suffix}", f"{label}_{suffix}"
        data = entry["inner"]["function"]
        inputs = [
            ["text" if argument == "self" else argument, rust_type]
            for argument, rust_type in data["sig"]["inputs"]
        ]
        data = {**data, "sig": {**data["sig"], "inputs": inputs}}
        item = Item(entry["id"], name, trait.module, entry["docs"] or "", data)
        self._function(item, label, target, scope, f"{entry['id']}_{suffix}")

    def _constant(self, item: Item) -> None:
        try:
            value = self.mapper.result(item.data["type"], Scope(module=item.module))
        except Unsupported as error:
            self._skip(_label(item), error.reason)
            return
        name = self._native_name(item)
        self._add(
            Binding(
                key=_label(item),
                kind="value",
                rust=f"fn add_c{item.id}(m: &Bound<'_, PyModule>) -> PyResult<()> "
                f"{{ m.add({rust_string(name)}, "
                f"r2p_guard(|| {_give(value, item.path, 'm.py()')})?) }}",
                stub=(f"{name}: _typing.Final[{value.python}]",),
                name=name,
                module=item.module,
                public_name=python_name(item.name),
                gives=value.uses,
                static=True,
            )
        )

    # Signatures

    def _call(self, data: Json, target: str, scope: Scope, owner: int | None) -> _Call:
        """Map a function.

        Raises:
            Unsupported: If any part of its signature can't cross.
        """
        if data["header"]["is_unsafe"]:
            raise Unsupported(Reason.UNSAFE)
        if data["header"]["is_async"]:
            raise Unsupported(Reason.ASYNC)
        generics = self.mapper.generics(data["generics"], scope)
        scope = replace(scope, generics=generics)
        receiver: Literal["", "&self", "&mut self"] = ""
        arguments: list[tuple[str, Value]] = []
        given: list[str] = []
        for position, (name, rust_type) in enumerate(data["sig"]["inputs"]):
            if name == "self" and owner is not None:
                receiver, passed = _receiver(rust_type)
                given.append(passed)
                continue
            value = self.mapper.argument(rust_type, scope)
            valid = is_identifier(name) and name != "_"
            argument = name if valid else f"arg{position}"
            given.append(value.apply(rust_name(python_name(argument))))
            if not value.hidden:
                arguments.append((argument, value))
        output = data["sig"]["output"]
        called = f"{target}({', '.join(given)})"
        returns_itself = receiver == "&mut self" and _returns_itself(output, scope)
        if owner is not None and returns_itself:
            called = called.replace("self.", "slf.", 1)
            return self._chained(called, tuple(arguments), owner)
        result, body, made = self._returned(output, called, scope)
        return _Call(tuple(arguments), result, body, made, receiver)

    def _chained(
        self, called: str, arguments: tuple[tuple[str, Value], ...], owner: int
    ) -> _Call:
        """Map ``&mut self -> &mut Self``, which is how Rust chains calls.

        Python gets the same object back, not a copy. A few methods return another
        object of the same type, such as a child, so compare the addresses.
        """
        wrapper = f"PyRefMut<'py, {wrapper_name(owner)}>"
        same = Value(wrapper, "{}", self.mapper.names[owner], frozenset([owner]))
        body = (
            "let own: *const _ = &slf.inner; "
            f"let returned: *const _ = {called}; "
            "if std::ptr::eq(own, returned) { Ok(()) } else { Err(r2p_error("
            '"This gives direct access to the inside of another object, which '
            "Python can't hold\")) }"
        )
        return _Call(arguments, same, body, receiver="slf")

    def _returned(
        self, output: Json | None, called: str, scope: Scope
    ) -> tuple[Value, str, str]:
        """Return the mapped result, the statements that make it, and its name."""
        if output is None:
            return Value("()", "{}", "None"), f"{called}; ", "()"
        output = self.mapper.resolve(output, scope)
        path = output.get("resolved_path")
        if path is None or path["path"].split("::")[-1] != "Result":
            return self.mapper.result(output, scope), f"let v = {called}; ", "v"
        # `io::Result<T>` and the like leave out the error, `fmt::Result` both.
        args = type_args(path)
        # First, so that a function that is left out doesn't count as raising it.
        value = self.mapper.result(args[0] if args else {"tuple": []}, scope)
        if len(args) > 1:
            failure = self._failure(args[1], scope)
        else:
            # Nothing says what the error is, only whether it could borrow.
            borrows = _NOT_STATIC.search(json.dumps(path)) is not None
            static = self._is_io(path, "Result") or not borrows
            failure = _map_error("{}", _BEHIND if static else "(None, None)")
        return value, f"let v = {called}{failure}?; ", "v"

    def _failure(self, error_type: Json, scope: Scope) -> str:
        """Return code that turns a Rust error into an exception."""
        error_type = self.mapper.resolve(error_type, scope)
        if error_type == {"tuple": []}:
            return _map_error(None, "(None, None)")
        path = error_type.get("resolved_path")
        if path is not None and path["path"].split("::")[-1] == "Box":
            boxed = self._boxed(type_args(path), scope)
            if boxed:
                return boxed
        behind = _BEHIND
        if _NOT_STATIC.search(json.dumps(error_type)):
            behind = "(None, None)"
        item = self.crate.types.get(path["id"]) if path else None
        if item is None:
            return _map_error("{}", behind)
        self.plan.errors.add(item.id)
        impls = [i for i, _ in self.crate.impls(item) if i["trait"] is not None]
        template = None
        for trait, style in (("Display", "{}"), ("Debug", "{:?}")):
            if template is None and any(self._is_std(impl, trait) for impl in impls):
                template = style
        made = "None"
        if item.id in self.mapper.classes:
            wrapped = self.mapper.instance(item.id).apply("r2p_e")
            made = f"r2p_object(r2p_py, {wrapped})"
        # Naming the type tells the stub which kinds a kept function can have.
        kind = f"R2pSeen::<{item.path}>(&r2p_e).kind()"
        if item.data["generics"]["params"]:
            # What a line of its own would need to say of the parameters is too
            # much to copy, so each function names the variants for itself.
            arms = "".join(self._kinds(item, item.path))
            kind = f"match &r2p_e {{ {arms}_ => None }}"
        return _map_error(template, behind, made, kind)

    def _kinds(self, item: Item, enum: str) -> Iterator[str]:
        """Yield the code that names each variant of an enum."""
        ids = item.data.get("variants", [])
        for variant in filter(None, map(self.crate.item, ids)):
            # Hidden variants have no name to give.
            if is_identifier(variant["name"]):
                name = rust_name(variant["name"])
                yield f'{enum}::{name} {{ .. }} => Some("{variant["name"]}"), '

    def _boxed(self, args: list[Json], scope: Scope) -> str:
        """Return code for a box that holds any error, or one of the crate's.

        Returns an empty string for other boxes. Their own type says enough.
        """
        if not args:
            return ""
        path = self.mapper.resolve(args[0], scope).get("resolved_path")
        # shortcut: a class has a size, except in crates that make their own
        # unsized types. Their functions are left out; ask the mapper if it matters.
        if path is not None and path["id"] in self.mapper.classes:
            return ".map_err(|r2p_e| *r2p_e)" + self._failure(args[0], scope)
        inner = args[0].get("dyn_trait")
        if inner is None or not inner["traits"]:
            return ""
        trait = inner["traits"][0]["trait"]
        is_error = trait["path"].split("::")[-1] == "Error" and self.crate.origin(
            trait["id"]
        ) in ("core", "std")
        if is_error and inner["lifetime"] in (None, "'static"):
            return _map_error("{}", "r2p_behind(r2p_py, &*r2p_e)")
        return ""

    def _is_error(self, item: Item) -> bool:
        """Return whether a type is an error that Rust can pass on as a cause."""
        return item.id in self.mapper.classes and any(
            impl["trait"] is not None and self._is_std(impl, "Error")
            for impl, _ in self.crate.impls(item)
        )

    def _look(self, item: Item) -> None:
        """Say which variant an error is, and which error it holds.

        It's a line of its own, so a variant that the documentation has and the
        build hasn't costs the names and not the functions that return the error.
        """
        is_error = self._is_error(item) or item.id in self.plan.errors
        if "variants" not in item.data or not is_error:
            return
        rust = self._known(item)
        if self._is_error(item):
            # Only an error can be found behind another one.
            rust += (
                f" fn look_{item.id}(error: &R2pError) -> Option<R2pLook<'_>> "
                f"{{ r2p_look_as::<{item.path}>(error) }}"
            )
        if rust:
            # No owner: it's needed even if Python never gets the class.
            key = f"{_label(item)} (kind)"
            self._add(Binding(key=key, kind="look", rust=rust.strip(), stub=()))

    def _known(self, item: Item) -> str:
        """Return the code that names the variants of an enum, if it can be written."""
        if item.data["generics"]["params"]:
            return ""  # See `_failure`.
        holds = []
        for variant in filter(None, map(self.crate.item, item.data["variants"])):
            held = self._held_error(variant, _own_scope(item))
            if held and is_identifier(variant["name"]):
                name = rust_name(variant["name"])
                holds.append(f"Self::{name} {{ {held}: inner, .. }} => Some(inner), ")
        return (
            f"impl R2pKnown for {item.path} {{ "
            "fn r2p_kind(&self) -> Option<&'static str> "
            f"{{ match self {{ {''.join(self._kinds(item, 'Self'))}_ => None }} }} "
            "fn r2p_held(&self) -> Option<&R2pError> "
            f"{{ match self {{ {''.join(holds)}_ => None }} }} }}"
        )

    def _held_error(self, variant: Json, scope: Scope) -> str:
        """Return the name of the field that holds another error, if there is one.

        Rust has `source` for this, but many crates don't fill it in.
        """
        kind = variant["inner"]["variant"]["kind"]
        if kind == "plain":
            return ""
        shape, data = next(iter(kind.items()))
        ids = data if shape == "tuple" else data["fields"]
        for position, entry in enumerate(map(self.crate.item, ids)):
            if entry is None:
                continue
            field_type = entry["inner"]["struct_field"]
            try:
                path = self.mapper.resolve(field_type, scope).get("resolved_path")
            except Unsupported:
                continue
            item = self.crate.types.get(path["id"]) if path else None
            if path and (self._is_io(path) or (item and self._is_error(item))):
                return str(position) if shape == "tuple" else rust_name(entry["name"])
        return ""

    def _is_io(self, path: Json, name: str = "Error") -> bool:
        """Return whether this is ``io::Error``, or another name ``io`` has."""
        entry = self.crate.paths.get(str(path["id"]))
        return entry is not None and entry["path"] in (
            ["std", "io", "error", name],
            ["core", "io", "error", name],
        )


# These ask an error what it is and what is behind it, if it can be asked.
_KIND = "R2pSeen(&r2p_e).kind()"
_BEHIND = "R2pSeen(&r2p_e).behind(r2p_py)"


def _map_error(
    template: str | None, behind: str = _BEHIND, made: str = "None", kind: str = _KIND
) -> str:
    """Return code that turns the error of a result into an exception.

    Args:
        template: How to print it, or None if it can't be printed.
        behind: Code for its kind and its cause, as Rust's own errors give them.
        made: Code for the object that goes with it. Uses the error up.
        kind: Code for the name of its variant.
    """
    text = '"The Rust code reported an error"'
    if template is not None:
        text = f'&format!("{template}", r2p_e)'
    # An error that may borrow can't be asked what it holds either.
    held = "None" if behind == "(None, None)" else "R2pSeen(&r2p_e).held(r2p_py)"
    return (
        f".map_err(|r2p_e| r2p_raise(r2p_py, {text}, {kind}, {held}, {behind}, {made}))"
    )


def _receiver(rust_type: Json) -> tuple[Literal["&self", "&mut self"], str]:
    if rust_type == {"generic": "Self"}:
        # Rust would use the value up. Python can't, so it keeps the original.
        return "&self", "self.inner.clone()"
    reference = rust_type.get("borrowed_ref")
    if reference is None or reference["type"] != {"generic": "Self"}:
        raise Unsupported(Reason.TYPE)
    if reference["is_mutable"]:
        return "&mut self", "&mut self.inner"
    return "&self", "&self.inner"


def _returns_itself(output: Json | None, scope: Scope) -> bool:
    reference = (output or {}).get("borrowed_ref")
    return (
        reference is not None
        and reference["is_mutable"]
        and reference["type"] in ({"generic": "Self"}, scope.self_type)
    )


def _own_scope(item: Item) -> Scope:
    return Scope(own_type(item), fixed=item.fixed, module=item.module)


def _borrowed(rust_type: Json) -> Json:
    return {"borrowed_ref": {"is_mutable": False, "type": rust_type}}


def _label(item: Item) -> str:
    return ".".join([*item.module, item.name])
