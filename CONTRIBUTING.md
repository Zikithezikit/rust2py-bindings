# Contributing

Thanks for helping. You need [uv](https://docs.astral.sh/uv/) and Rust 1.99 or 1.100 (`rustup toolchain install 1.100.1`).

```bash
git clone https://github.com/Zikithezikit/rust2py-bindings
cd rust2py-bindings
scripts/check.sh               # lint, types and tests, under a minute once warm
uv run pytest -m crates        # wraps 25 real crates, several minutes
```

Set `TEST_TARGET_DIR` to a folder to keep compiled dependencies between test runs.

## How it works

A run goes through these modules in order:

1. `toolchain` finds Rust and checks that it can link.
2. `project` writes a small Cargo project that depends on the crate, and runs cargo.
3. `api` reads the description of the crate that rustdoc writes as JSON.
4. `mapping` decides how each type crosses between Rust and Python.
5. `bindings` makes one binding for each thing that Python will see. Each is one line of Rust.
6. `prune` compiles the result. An error points to a line, so the binding on that line is dropped, and everything that needs it. Repeat until it compiles.
7. `package` builds the wheel, imports it in a clean process, and installs or saves it.

The compiler has the last word, so a mapping may be optimistic. It must never be wrong in a way that compiles: a binding that gives a wrong answer is worse than none.

## Branches and pull requests

- `dev` is where work happens. `main` is the last release.
- Branch from `dev` as `<type>/<issue>-<short-name>`, such as `fix/12-empty-enums`.
- Open pull requests against `dev`. They are rebase-merged, so every commit has to pass `scripts/check.sh` by itself: `git rebase --exec scripts/check.sh dev`
- Nobody pushes to `main` or `dev` directly. Force-push only your own branch, with `--force-with-lease`.

## Commits

- [Conventional Commits](https://www.conventionalcommits.org/): `feat`, `fix`, `test`, `ci`, `docs`, `security`, `refactor`, `build`, `chore`.
- Fix a problem in the commit that has it, not in a new one on top: `git commit --fixup=<commit>`, then `GIT_SEQUENCE_EDITOR=: git rebase -i --autosquash dev`
- Keep refactoring apart from changes in behavior.

## Code rules

These follow NASA's [Power of Ten](https://en.wikipedia.org/wiki/The_Power_of_10:_Rules_for_Developing_Safety-Critical_Code), as far as they make sense in Python.

- Every loop and every recursion has a limit you can point to.
- Functions are at most 60 lines, and simple enough for the complexity check. Both are tested.
- Check every return code. Assert what must be true inside the code, and raise a `UserError` in plain English for what a user can cause.
- No warnings from ruff or mypy. A `noqa` needs its reason next to it.
- No `unsafe` in generated code.
- Text from a crate goes into generated files only through `text.py` or after `is_identifier`.
- Never loosen a test to make it pass.
- No new runtime dependency without discussing it first.

## Moving to a new Rust, PyO3 or maturin

- The JSON from rustdoc has a version that changes with Rust. When it does, update `FORMAT_VERSION` in `api.py` and the range in `toolchain.py` together.
- `PYO3_VERSION` in `project.py` and `tests/hello/Cargo.toml` move together.
- maturin is pinned in `pyproject.toml`, and generated projects get the same version.
- Run `uv run pytest -m crates` for each of them.

## Releasing

1. On `dev`, set the version in `pyproject.toml`, run `uv lock`, and give the Unreleased section of `CHANGELOG.md` its version and date. Commit as `chore: release X.Y.Z`.
2. Bring `main` up to `dev`, wait for CI, then push the tag `vX.Y.Z` from `main`.
3. The release workflow builds, tries the wheel on three systems and waits for approval in the `pypi` environment.

## License

Contributions are licensed as MIT OR Apache-2.0, like the project.
