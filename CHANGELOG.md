# Changelog

## Unreleased

The first release.

- Added: `rust2py-bindings CRATE` builds a Python package from a crate on crates.io or in a local folder, checks that it imports, and installs it. Functions, structs, enums, constants, errors and the crate's own traits are covered. What can't work in Python is left out, and `--why` lists it with the reason.
- Added: `--project FOLDER` writes a project to keep and build on. Later runs update the generated files and leave the others alone.
- Added: `--features` switches on optional parts of a crate.
- Added: everything that goes wrong is an exception that `except Exception` catches. Arguments that don't fit raise `TypeError`, `ValueError` or `OverflowError` and name the argument. Errors, panics and unusable results of the Rust code raise `RustError`, whose `kind` and `error` say which one it is, and whose `__cause__` is the error behind it. A `RustError` can be pickled.
- Added: packages come with type stubs and with the documentation of the crate.
