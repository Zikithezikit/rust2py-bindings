"""Wraps a crate that has one of everything, and uses the result."""

import datetime
import functools
import importlib
import os
import pickle
import subprocess
import sys
import threading
import zipfile
from collections.abc import Callable, Iterator
from copy import copy as shallow
from copy import deepcopy
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from rust2py_bindings import package as packaging
from rust2py_bindings.cli import main

SHAPES = Path(__file__).parent / "fixtures" / "shapes"


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("shapes")
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(folder)
        patch.setattr(packaging, "can_install", lambda: False)
        with (folder / "out.txt").open("w", encoding="utf-8") as out:
            patch.setattr(sys, "stdout", out)
            assert main([str(SHAPES), "--why", "--features", "extra"]) == 0
    (wheel,) = folder.glob("*.whl")
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(folder / "site")
    return folder


@pytest.fixture(scope="module")
def m(built: Path) -> Iterator[ModuleType]:
    sys.path.insert(0, str(built / "site"))
    yield importlib.import_module("shapes_rs")
    sys.path.remove(str(built / "site"))


def test_fields_and_constructor(m: ModuleType) -> None:
    point = m.Point(1.5, 2.0, None, "a")
    assert (point.x, point.y, point.lambda_, point.type) == (1.5, 2.0, None, "a")
    point.x, point.lambda_ = 3.0, 4
    assert (point.x, point.lambda_) == (3.0, 4)
    with pytest.raises(TypeError):
        point.x = "wide"


def test_methods(m: ModuleType) -> None:
    point = m.Point(1.0, 2.0, None, "a")
    assert point.shift(1.0, 1.0).shift(1.0, 1.0) is point
    assert point.into_pair() == (3.0, 4.0) == (point.x, point.y)
    assert point.str() == "a"
    assert point.label("<") == "<a" and point.label("<", suffix=">") == "<a>"
    other = m.Point(0.0, 0.0, None, "")
    point.drain_into(other)
    assert (point.x, other.x) == (0.0, 3.0)
    with pytest.raises(RuntimeError):
        point.drain_into(point)
    assert m.Point(0.0, 0.0, None, "") == m.Point.ORIGIN


def test_returning_itself_or_another(m: ModuleType) -> None:
    node = m.Node()
    assert node.last() is node.add("child") is node.last.__self__
    with pytest.raises(m.RustError, match="inside of another object"):
        node.last()


def test_comparing_printing_hashing(m: ModuleType) -> None:
    a, b = m.Point(1.0, 0.0, None, ""), m.Point(2.0, 0.0, None, "")
    assert a < b and a != b and a != 1 and (a == "a") is False
    nan = m.Point(float("nan"), 0.0, None, "")
    assert nan != nan and not nan < a
    assert repr(a).startswith("Point { x: 1.0")
    with pytest.raises(TypeError):
        hash(a)
    with pytest.raises(TypeError):
        assert a < 1
    assert {m.Level.Low: 1}[m.Level.Low] == 1
    assert m.Level.Low < m.Level.High


def test_enums(m: ModuleType) -> None:
    assert repr(m.Level.None_) == "None"
    assert m.Shape.Empty.area() == 0.0
    assert m.Shape.Circle(2.0).area() == 12.0
    assert m.Shape.Box(width=2.0, height=3.0).area() == 6.0
    assert m.Level.from_str("low") == m.Level.Low


def test_lists_of_own_types(m: ModuleType) -> None:
    shapes = [m.Shape.Circle(1.0), m.Shape.Box(1.0, 2.0)]
    assert m.total_area(shapes) == 5.0
    everything, last = m.split(shapes)
    assert everything == shapes and last == shapes[-1]
    assert m.split([]) == ([], None)


def test_errors(m: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(m.RustError, match="size -1 is negative"):
        m.circle(-1.0)
    with pytest.raises(m.RustError, match="reported an error"):
        m.Level.from_str("?")
    with pytest.raises(m.RustError):
        m.read_text(tmp_path / "missing")


def test_telling_errors_apart(m: ModuleType, tmp_path: Path) -> None:
    def caught(call: Callable[..., object], *arguments: object) -> Any:
        with pytest.raises(m.RustError) as error:
            call(*arguments)
        return error.value

    error = caught(m.circle, -1.0)
    assert (error.kind, str(error)) == ("Negative", "size -1 is negative")
    assert isinstance(error.error, m.ShapeError) and str(error.error) == str(error)

    error = caught(m.limited, 10)
    assert error.kind is None and error.error.limit == 9
    # Its type can't come along, but the function and the kind do.
    error = caught(m.untie, 1)
    assert (error.kind, error.error, str(error)) == ("Knot", None, "Knot(1)")
    error = caught(m.read_text, tmp_path / "missing")
    assert (error.kind, error.error) == ("NotFound", None)
    error = caught(m.Level.from_str, "?")
    assert (error.kind, error.error) == (None, None)
    error = caught(m.divide, 1, 0)
    assert (error.kind, error.error) == (None, None)
    # An error without a cause must not claim to hide what was being handled.
    error = caught(m.limited, 10)
    assert (error.__cause__, error.__suppress_context__) == (None, False)

    # Rust doesn't know that this one is an error, and it still says what it holds.
    error = caught(m.open, tmp_path / "missing")
    assert (error.kind, error.__cause__.kind) == ("Disk", "NotFound")
    assert isinstance(error.error, m.Trouble)
    error = caught(m.open_boxed, tmp_path / "missing")
    assert (error.kind, error.error) == ("NotFound", None)
    (tmp_path / "shape").write_text("-1")
    error = caught(m.load_boxed, tmp_path / "shape")
    assert (error.kind, error.__cause__.kind) == ("Shape", "Negative")
    assert isinstance(error.error, m.LoadError)
    # These types never get to Python, and their errors still say which one it is.
    assert (caught(m.refuse, "no").kind, caught(m.fail, 1).kind) == ("Word", "Odd")
    assert (caught(m.fuss, 1).kind, caught(m.fuss_twice, 1).kind) == ("Fussy", "Odd")
    assert isinstance(caught(m.fail, 1).error, m.CodeFailure)
    assert (caught(m.quote, "no").kind, str(caught(m.quote, "no"))) == (
        *("Word", 'Word("no")'),
    )
    # The names of this one don't compile, which must not cost the function.
    assert (caught(m.patch).kind, str(caught(m.patch))) == (None, "Always")
    error = caught(m.complain, "no")
    assert (error.kind, str(error)) == (None, "no")


def test_errors_can_leave_the_process(m: ModuleType) -> None:
    with pytest.raises(m.RustError) as caught:
        m.circle(-1.0)
    error = caught.value
    error.__notes__ = ["while drawing"]
    globals()["type"] = "shadowed"  # Scripts do this, and it must not matter.
    try:
        copies = (pickle.loads(pickle.dumps(error)), deepcopy(error), shallow(error))
    finally:
        del globals()["type"]
    for copy in copies:
        assert copy.__class__ is m.RustError and copy.__notes__ == error.__notes__
        assert (str(copy), copy.kind) == ("size -1 is negative", "Negative")
    # The object can't be sent. Only a plain copy still has it.
    assert [copy.error for copy in copies] == [None, None, error.error]
    with pytest.raises(m.RustPanic) as panic:
        m.divide(1, 0)
    assert type(pickle.loads(pickle.dumps(panic.value))) is m.RustPanic


def test_errors_behind_an_error(m: ModuleType, tmp_path: Path) -> None:
    def chain(text: str | None, nested: int = 0) -> list[tuple[str | None, str]]:
        file = tmp_path / "shape"
        if text is not None:
            file.write_text(text)
        with pytest.raises(m.RustError) as caught:
            m.load(file, nested)
        found, error = [], caught.value
        while error is not None:
            assert type(error) is m.RustError
            found.append((error.kind, str(error)))
            error = error.__cause__
        return found

    top = "can't load the shape"
    first, second = chain(None)
    assert first == ("Io", top) and second[0] == "NotFound"
    assert chain("-1") == [("Shape", top), ("Negative", "size -1 is negative")]
    assert chain("") == [("Hidden", top), ("Empty", "the file is empty")]
    assert chain("?") == [("Number", top), (None, "invalid float literal")]
    assert [kind for kind, _ in chain("-1", 2)] == [
        *("Nested", "Nested", "Shape", "Negative")
    ]
    assert len(chain("-1", 200)) == 17  # It has to end somewhere.


def message(error: type[Exception], call: Callable[[], object]) -> str:
    """Return what exactly this exception says, and not a subclass of it."""
    with pytest.raises(error) as caught:
        call()
    assert caught.type is error
    return str(caught.value)


def test_arguments_that_do_not_fit(m: ModuleType) -> None:
    wrong = "argument 'a' expects int (-2147483648 to 2147483647): "
    assert message(TypeError, lambda: m.divide("1", 1)).startswith(wrong)
    assert message(OverflowError, lambda: m.divide(2**40, 1)).startswith(wrong)
    text = message(OverflowError, lambda: m.containers([], {"a": -1}, set()))
    assert text.startswith("argument 'ages' expects dict[str, int] (0 to 4294967295)")
    text = message(TypeError, lambda: m.total_area([m.Shape.Empty, 1]))
    assert text.startswith("argument 'shapes' expects Sequence[Shape]: ")
    text = message(ValueError, lambda: m.shout("\ud800"))
    assert text.startswith("argument 'text' expects str: ")
    text = message(ValueError, lambda: m.twice(datetime.timedelta(-1)))
    assert text.startswith("argument 'wait' expects timedelta (not negative): ")
    text = message(TypeError, lambda: m.next_day(datetime.datetime(2020, 1, 1)))
    assert "expects datetime (with a timezone, from 1970 on)" in text
    assert "'suffix' expects str | None" in message(
        TypeError, lambda: m.Point.ORIGIN.label("", 1)
    )
    point = m.Point(0.0, 0.0, None, "")
    text = message(OverflowError, lambda: setattr(point, "lambda_", 2**40))
    assert text.startswith("argument 'lambda_' expects int | None (")
    text = message(RuntimeError, lambda: point.drain_into(point))
    assert text.startswith("argument 'other' is already in use")


def test_errors_of_the_caller_pass_through(m: ModuleType) -> None:
    class Odd:
        def __init__(self, error: Exception) -> None:
            self.error = error

        def __index__(self) -> int:
            raise self.error

    with pytest.raises(KeyError, match="mine"):
        m.divide(Odd(KeyError("mine")), 1)
    with pytest.raises(ValueError, match="argument 'a' .*mine") as error:
        m.divide(Odd(ValueError("mine")), 1)
    assert repr(error.value.__cause__) == "ValueError('mine')"
    # Only an object that is in use is reported as one.
    assert message(RuntimeError, lambda: m.divide(Odd(RuntimeError("mine")), 1)) == (
        "mine"
    )
    borrowed = "Already borrowed"  # What PyO3 says, here said by the caller.
    assert message(RuntimeError, lambda: m.divide(Odd(RuntimeError(borrowed)), 1)) == (
        borrowed
    )


def test_small_floats_do_not_turn_into_infinity(m: ModuleType) -> None:
    assert m.half(1.0, [2.0], [3.0, 4.0]) == 5.0
    assert m.half(float("inf"), [], [0.0, 0.0]) == float("inf")
    calls = (
        lambda: m.half(1e300, [], [0.0, 0.0]),
        lambda: m.half(0.0, [1e300], [0.0, 0.0]),
        lambda: m.half(0.0, [], [0.0, 1e300]),
    )
    nothing: tuple[Any, ...] = ((0.0, 1), {}, None, [])
    assert m.hidden((1.0, 1), {"a": 2.0}, (3.0, 4.0), [[5.0], [6.0]]) == 21.0
    assert m.hidden(*nothing) == 0.0
    for position, value in enumerate(
        ((1e300, 1), {"a": 1e300}, (0.0, 1e300), [[], [1e300]])
    ):
        given = (*nothing[:position], value, *nothing[position + 1 :])
        assert "32 bits" in message(OverflowError, functools.partial(m.hidden, *given))
    assert (m.optional(), m.optional(1.0, [2.0, 3.0], "here")) == (0, 4)
    for call in calls:
        assert "32 bits" in message(OverflowError, call)


def test_results_that_borrow_from_arguments(m: ModuleType) -> None:
    assert m.trim([1.0, 2.0, 3.0]) == [1.0, 2.0]
    assert (m.pick(1.0, None), m.pick(None, (2.0, 3.0)), m.pick()) == (1.0, 3.0, None)
    assert m.tail(b"abcd") == b"cd"
    assert (m.count(), m.count(["a", "b"], [m.Shape.Empty])) == (0, 3)
    assert (m.unbox(None), m.unbox(1.5)) == (0.0, 1.5)
    assert "32 bits" in message(OverflowError, lambda: m.trim([1e300]))
    assert "32 bits" in message(OverflowError, lambda: m.pick(None, (0.0, 1e300)))


def test_results_that_do_not_fit(m: ModuleType) -> None:
    day = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
    assert m.next_day(day) == day + datetime.timedelta(1)
    for call in (m.forever, m.moon_landing):
        assert message(m.RustError, call).startswith("Python can't hold what the Rust")


def test_panic_is_an_ordinary_exception(
    m: ModuleType, capfd: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(Exception, match="divide by zero") as error:
        m.divide(1, 0)
    assert isinstance(error.value, m.RustPanic | m.RustError)
    assert m.divide(6, 3) == 2
    assert capfd.readouterr().err == ""


def test_containers_and_std_types(m: ModuleType, tmp_path: Path) -> None:
    assert m.containers(["a"], {"b": 2}, {1, 2}) == {"a": [4]}
    assert m.joined(["a", "b"], "-") == "a-b"
    assert m.shout("a") == "A"
    second = datetime.timedelta(seconds=1)
    assert m.twice(second) == 2 * second
    assert m.parent(tmp_path) == tmp_path.parent
    assert m.compare(1, 2) == -1
    assert m.list(2) == b"\x01\x01"
    (tmp_path / "f").write_text("hi")
    assert m.read_text(tmp_path / "f") == "hi"


def test_fixed_lengths(m: ModuleType) -> None:
    assert m.sum_key(b"\x01\x01\x01\x01", [2, 3]) == 11
    with pytest.raises(ValueError, match="'key' expects 4 bytes, got 1"):
        m.sum_key(b"\x01", [2, 3])
    with pytest.raises(ValueError, match="'weights' expects 2 items, got 3"):
        m.sum_key(b"\x01\x01\x01\x01", [1, 2, 3])


def test_iterator(m: ModuleType) -> None:
    assert list(m.Counter(3)) == [2, 1, 0]
    assert m.Counter(3).peek() == 3


def test_traits(m: ModuleType) -> None:
    assert m.louder("hey") == "hey!"
    assert m.Level.Low.louder() == "Low!"


def test_aliases_of_generic_types(m: ModuleType) -> None:
    numbers, words = m.NumberStack(), m.WordStack()
    numbers.push(2)
    numbers.push(3)
    words.push("a")
    assert numbers.sum() == 5 and numbers.pop() == 3 and words.pop() == "a"
    assert not hasattr(words, "sum")
    with pytest.raises(TypeError):
        words.push(1)


def test_modules(m: ModuleType) -> None:
    assert m.RustError_(3).code == 3 and issubclass(m.RustPanic, m.RustError)
    assert m.deep.make().__class__ is m.deep.Point is not m.Point
    assert m.deep.deeper.depth() == 2
    assert m.deep.Point.__module__ == "shapes_rs.deep"
    assert (m.CORNERS, m.GREETING, m.extra()) == (4, "hello", 42)


def test_docs(m: ModuleType) -> None:
    assert m.Point.__doc__.startswith('A point. Tricky docs: """ \\ \\" {braces}')
    assert "Rust" not in m.Point.__doc__
    assert m.Point.x.__doc__ == "Distance to the right."
    assert m.__doc__.startswith("Every kind of item")


def test_threads(m: ModuleType) -> None:
    results: list[int] = []
    threads = [
        threading.Thread(target=lambda: results.append(m.divide(8, 2)))
        for _ in range(8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [4] * 8


def test_stub_passes_a_type_checker(built: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "mypy", "--strict", str(built / "site" / "shapes_rs")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout


def test_type_checkers_know_every_kind(built: Path, tmp_path: Path) -> None:
    script = tmp_path / "script.py"
    script.write_text(
        "from shapes_rs import RustError\n"
        "def check(error: RustError) -> None:\n"
        "    assert error.kind != 'Negative' and error.kind != 'Empty'\n"
        "    assert error.kind != 'NotFound' and error.kind is not None\n"
        "    assert error.kind != 'Negativ'\n"
        # A variant of something that is never an error isn't a kind.
        "    assert error.kind != 'Circle'\n"
        # Nor one of an error that no function in the package can report.
        "    assert error.kind != 'Silent'\n"
    )
    command = [sys.executable, "-m", "mypy", "--strict", str(script)]
    path = {**os.environ, "MYPYPATH": str(built / "site")}
    result = subprocess.run(
        command, capture_output=True, text=True, cwd=tmp_path, env=path
    )
    assert "Found 3 errors" in result.stdout, result.stdout
    assert all(f"script.py:{line}" in result.stdout for line in (5, 6, 7))


def test_everything_left_out_is_explained(built: Path) -> None:
    reasons: dict[str, set[str]] = {}
    reason = ""
    for line in (built / "out.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("    "):
            reasons.setdefault(reason, set()).add(line.strip())
        elif line.startswith("  "):
            reason = line.strip()
    assert reasons == {
        "Holds or returns a view into other data, which Python can't keep safely:": {
            *("View", "view", "Refused"),
        },
        "Uses a type that has no Python counterpart yet:": {
            *("groups", "pairs", "LoadError.Io", "LoadError.Number", "Trouble.Disk")
        },
        "Can't be moved between threads, which Python needs:": {"Shared", "Tangled"},
        "Needs a type that was left out:": {"unwrap_shared"},
        "Can crash Python if used wrongly:": {"peek"},
        "Could not be translated safely:": {"Patchy.Documented", "whisper"},
        "Nothing available from Python creates or returns one:": {"Motto"},
        "Runs asynchronously, which isn't supported yet:": {"later"},
        "Needs a function to call back, which isn't supported yet:": {"apply"},
        "Accepts many possible types, and none could be chosen safely:": {
            *("largest", "Picky")
        },
        "Changes a value you pass in, and Python wouldn't see the change:": {"fill"},
        "Gives direct access to the inside of another object:": {
            "Point.x_mut",
            "Node.leaked",
        },
        "Needs a copy of a value that can't be copied:": {
            *("Counter.consume", "LoadError.Shape", "LoadError.Nested"),
            "LoadError.Hidden",
        },
    }


def test_wheel_version(built: Path) -> None:
    (wheel,) = built.glob("*.whl")
    assert wheel.name.startswith("rust2py_bindings_shapes-0.1.0b2-")
