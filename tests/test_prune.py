"""Dropping what doesn't work, with a compiler that says what we want."""

from pathlib import Path

import pytest

from rust2py_bindings.bindings import Binding, Plan
from rust2py_bindings.errors import UserError
from rust2py_bindings.mapping import Reason
from rust2py_bindings.project import Cargo, CompileError, Target
from rust2py_bindings.prune import MAX_ROUNDS, prune

DEMO = Target("demo", "1.0.0", "demo", "demo", ("std",), "")


class FakeCargo(Cargo):
    """Rejects each line that contains a given word."""

    def __init__(self, folder: Path, *words: str) -> None:
        super().__init__(folder, {})
        (folder / "src").mkdir()
        self.words = words
        self.rounds = 0

    def check(self) -> tuple[bool, list[CompileError]]:
        self.rounds += 1
        lines = (self.folder / "src" / "lib.rs").read_text().splitlines()
        errors = [
            CompileError((number,), "E0277", f"no {word}", "")
            for number, line in enumerate(lines, 1)
            for word in self.words
            if word in line
        ]
        self.log.append("")
        return not errors, errors


def function(name: str, **changes: object) -> Binding:
    rust = f"fn {name}() {{}} fn add_{name}(m: M) {{}}"
    return Binding(name, "function", rust, (), name=name, static=True, **changes)  # type: ignore[arg-type]


def a_class(type_id: int, name: str) -> Binding:
    return Binding(name, "class", f"struct {name};", (), owner=type_id, name=name)


def method(type_id: int, name: str, **changes: object) -> Binding:
    return Binding(name, "method", f"fn {name}() {{}}", (), owner=type_id, **changes)  # type: ignore[arg-type]


def test_only_the_broken_item_goes(tmp_path: Path) -> None:
    cargo = FakeCargo(tmp_path, "bad")
    outcome = prune(cargo, DEMO, Plan([function("good"), function("bad")]), "demo")
    assert [item.key for item in outcome.bindings] == ["good"]
    assert outcome.skipped == {"bad": Reason.COMPILER}
    assert cargo.rounds == 2


def test_users_of_a_dropped_class_go_with_it(tmp_path: Path) -> None:
    plan = Plan(
        [
            a_class(1, "Broken"),
            method(1, "Broken.touch"),
            function("make", gives=frozenset([1])),
            function("take", takes=frozenset([1])),
            function("other"),
        ]
    )
    outcome = prune(FakeCargo(tmp_path, "Broken;"), DEMO, plan, "demo")
    assert [item.key for item in outcome.bindings] == ["other"]
    assert outcome.skipped == {
        "Broken": Reason.COMPILER,
        "make": Reason.NEEDS_LEFT_OUT,
        "take": Reason.NEEDS_LEFT_OUT,
    }


def test_classes_nobody_can_get(tmp_path: Path) -> None:
    both = frozenset([1])
    plan = Plan(
        [
            a_class(1, "Lost"),
            # Needs one to give one, so it's no way in.
            function("convert", takes=both, gives=both),
            a_class(2, "MyError"),
            function("other"),
        ],
        errors={2},
    )
    outcome = prune(FakeCargo(tmp_path), DEMO, plan, "demo")
    assert [item.key for item in outcome.bindings] == ["other"]
    assert outcome.skipped == {
        "Lost": Reason.NO_WAY_TO_GET_ONE,
        "convert": Reason.NEEDS_LEFT_OUT,
    }


def test_never_an_empty_package(tmp_path: Path) -> None:
    made = method(1, "Only.new", gives=frozenset([1]), static=True)
    plan = Plan([a_class(1, "Only"), made], {"a": Reason.UNSAFE, "b": Reason.UNSAFE})
    with pytest.raises(UserError, match="(?s)Nothing in demo.*2  Can crash Python"):
        prune(FakeCargo(tmp_path), DEMO, plan, "demo")


def test_gives_up_when_the_error_is_not_ours(tmp_path: Path) -> None:
    class Elsewhere(FakeCargo):
        def check(self) -> tuple[bool, list[CompileError]]:
            return False, [CompileError((), "", "x", "x", elsewhere=True)]

    class Unknown(FakeCargo):
        def check(self) -> tuple[bool, list[CompileError]]:
            self.log.append("strange")
            return False, []

    for number, (kind, message) in enumerate(
        [(Elsewhere, "doesn't build on this computer"), (Unknown, "isn't clear")]
    ):
        folder = tmp_path / str(number)
        folder.mkdir()
        with pytest.raises(UserError, match=message):
            prune(kind(folder), DEMO, Plan([function("f")]), "demo")


def test_the_loop_is_bounded(tmp_path: Path) -> None:
    names = [f"f{i:03}" for i in range(MAX_ROUNDS + 5)]

    class OneByOne(FakeCargo):
        def check(self) -> tuple[bool, list[CompileError]]:
            return False, super().check()[1][:1]

    cargo = OneByOne(tmp_path, "fn add_f")
    with pytest.raises(UserError, match="isn't clear"):
        prune(cargo, DEMO, Plan([function(name) for name in names]), "demo")
    assert cargo.rounds == MAX_ROUNDS
