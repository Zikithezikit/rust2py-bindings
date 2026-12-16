"""Finds the bindings that really work, by asking the Rust compiler."""

from __future__ import annotations

from dataclasses import dataclass

from rust2py_bindings.bindings import Binding, Plan
from rust2py_bindings.generate import rust_source
from rust2py_bindings.mapping import Reason
from rust2py_bindings.project import (
    Cargo,
    CompileError,
    Target,
    explain_broken_crate,
    random_generator,
)

# Every round drops at least one binding. Real crates need three at most.
MAX_ROUNDS = 20


@dataclass(frozen=True)
class Outcome:
    """What is left after dropping everything that doesn't work.

    Attributes:
        bindings: What the package will hold.
        skipped: Everything left out, and why.
    """

    bindings: list[Binding]
    skipped: dict[str, Reason]


def prune(cargo: Cargo, target: Target, plan: Plan, package: str) -> Outcome:
    """Drop bindings until the project compiles.

    Args:
        cargo: The project. Its ``src/lib.rs`` is rewritten.
        target: The crate being wrapped.
        plan: What to try.
        package: The import name of the Python package.

    Raises:
        UserError: If nothing useful is left, or the crate itself doesn't build.
    """
    source = cargo.folder / "src" / "lib.rs"
    skipped = dict(plan.skipped)
    bindings = plan.bindings
    for _ in range(MAX_ROUNDS):
        bindings = _drop_useless(bindings, skipped, plan.errors)
        if not any(binding.is_useful for binding in bindings):
            raise cargo.failure(_nothing_left(target, skipped))
        text, owners = rust_source(bindings, package, random_generator(target))
        source.write_text(text, encoding="utf-8", newline="\n")
        compiled, errors = cargo.check()
        if compiled:
            return Outcome(bindings, _without_members(skipped, plan, bindings))
        if any(error.elsewhere for error in errors):
            broken = "\n".join(error.rendered for error in errors if error.elsewhere)
            raise cargo.failure(explain_broken_crate(target, broken))
        dropped = _blame(errors, owners)
        if not dropped:
            raise cargo.failure(_explain_unknown(target, cargo.log[-1]))
        skipped.update(dropped)
        bindings = [binding for binding in bindings if binding.key not in dropped]
    raise cargo.failure(_explain_unknown(target, ""))


def _without_members(
    skipped: dict[str, Reason], plan: Plan, kept: list[Binding]
) -> dict[str, Reason]:
    """Report a class that was left out once, and not member by member."""
    present = {item.key for item in kept}
    gone = tuple(
        f"{item.key}."
        for item in plan.bindings
        if item.kind == "class" and item.key not in present
    )
    # Nobody asked for the lines that only name the kinds of an error.
    plumbing = {item.key for item in plan.bindings if item.kind == "look"}
    return {
        key: why
        for key, why in skipped.items()
        if not key.startswith(gone) and key not in plumbing
    }


def _blame(errors: list[CompileError], owners: dict[int, str]) -> dict[str, Reason]:
    """Return the bindings behind the errors, with the reason for each."""
    dropped: dict[str, Reason] = {}
    for error in errors:
        for line in error.lines:
            if line in owners:
                dropped.setdefault(owners[line], _reason(error))
                break
    return dropped


def _reason(error: CompileError) -> Reason:
    if "between threads" in error.message:
        return Reason.THREADS
    if "Clone" in error.message or "`clone`" in error.message:
        return Reason.COPY
    return Reason.COMPILER


def _drop_useless(
    bindings: list[Binding], skipped: dict[str, Reason], errors: set[int]
) -> list[Binding]:
    """Drop what Python could see but never use, and note why."""
    classes = {item.owner for item in bindings if item.kind == "class"}
    keys = {item.key for item in bindings}
    kept = []
    for item in bindings:
        if item.owner is not None and item.owner not in classes:
            continue  # The report has the class itself.
        if not (item.takes | item.gives) <= classes or item.needs not in {None, *keys}:
            skipped.setdefault(item.key, Reason.NEEDS_LEFT_OUT)
            continue
        kept.append(item)

    obtainable, static = _obtainable(kept)
    result = []
    for item in kept:
        if item.owner is not None and item.owner not in obtainable:
            # Static methods need no instance, so they can still be worth having.
            if item.owner not in static:
                if item.kind == "class" and item.owner not in errors:
                    skipped.setdefault(item.key, Reason.NO_WAY_TO_GET_ONE)
                continue
            if item.kind != "class" and not item.static:
                skipped.setdefault(item.key, Reason.NO_WAY_TO_GET_ONE)
                continue
        if not item.takes <= obtainable:
            skipped.setdefault(item.key, Reason.NEEDS_LEFT_OUT)
            continue
        result.append(item)
    return result


def _obtainable(bindings: list[Binding]) -> tuple[set[int], set[int]]:
    """Find the classes that Python can get an instance of.

    Returns:
        Those, and the classes with static methods that can be called.
    """
    obtainable: set[int] = set()
    static: set[int] = set()
    # Each round finds at least one more class, or is the last.
    for _ in range(len(bindings) + 1):
        usable = [
            item
            for item in bindings
            if item.kind != "class"
            and item.takes <= obtainable
            and (item.static or item.owner in obtainable)
        ]
        static = {
            item.owner for item in usable if item.static and item.owner is not None
        }
        found = obtainable.union(*(item.gives | item.raises for item in usable))
        if found == obtainable:
            break
        obtainable = found
    return obtainable, static


def _nothing_left(target: Target, skipped: dict[str, Reason]) -> str:
    message = f"Nothing in {target.name} {target.version} can be used from Python yet."
    if not skipped:
        return message + " It has no public functions or types."
    counts: dict[Reason, int] = {}
    for reason in skipped.values():
        counts[reason] = counts.get(reason, 0) + 1
    ordered = sorted(counts.items(), key=lambda entry: -entry[1])
    lines = [f"  {count:>4}  {reason.value}" for reason, count in ordered]
    return "\n".join([f"{message} Why, with the number of items:", *lines])


def _explain_unknown(target: Target, output: str) -> str:
    if "linking with" in output or "linker" in output:
        return f"{target.name} could not be linked on this computer. See the log."
    return (
        f"{target.name} {target.version} could not be wrapped, and the cause isn't "
        "clear. Please report it with the log: "
        "https://github.com/Zikithezikit/rust2py-bindings/issues"
    )
