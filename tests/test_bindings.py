"""Planning and generating code, without a compiler."""

import re

from rust2py_bindings.api import Crate, Item
from rust2py_bindings.bindings import Binding, make_plan
from rust2py_bindings.generate import rust_source
from rust2py_bindings.mapping import Value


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


def test_documentation_does_not_pass_for_code() -> None:
    made = "r2p_object(r2p_py, C{} {{ inner: r2p_e }})"
    rust = f'#[doc = "say \\"{made.format(7)}\\""] fn f() {{ {made.format(9)} }}'
    assert Binding(key="f", kind="function", rust=rust, stub=()).raises == {9}


def test_a_range_is_only_given_if_it_holds_for_every_number() -> None:
    pair = "tuple[int, int]"
    assert Value("u8", "{}", "int").expected == "int (0 to 255)"
    assert Value("(u8, u8)", "{}", pair).expected == pair + " (0 to 255)"
    for mixed in ("(u8, usize)", "(u8, i8)", "(u8, i128)"):
        assert Value(mixed, "{}", pair).expected == pair
