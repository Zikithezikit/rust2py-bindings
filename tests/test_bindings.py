"""Planning and generating code, without a compiler."""

import re

from rust2py_bindings.api import Crate, Item
from rust2py_bindings.bindings import make_plan
from rust2py_bindings.generate import rust_source


def test_no_function_is_named_like_a_number_type() -> None:
    """Rust calls `f32` ambiguous if it's also a function, and drops the item."""
    data = {
        "header": {"is_unsafe": False, "is_async": False},
        "generics": {"params": [], "where_predicates": []},
        "sig": {"inputs": [], "output": None},
    }
    crate = Crate("", {}, {})
    crate.functions = [Item(n, f"do_{n}", (), "", data) for n in (16, 32, 64, 128)]
    source, _ = rust_source(make_plan(crate, "p", has_rng=False).bindings, "p", "")
    names = re.findall(r"\bfn (\w+)\(", source)
    assert len(names) > 8
    assert not {"f16", "f32", "f64", "f128"}.intersection(names)
