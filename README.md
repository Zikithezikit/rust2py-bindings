# rust2py-bindings

Turn a Rust crate into a Python package with one command. You don't need to know Rust.

```console
$ pip install rust2py-bindings
$ rust2py-bindings semver
```

```python
import semver_rs

version = semver_rs.Version.parse("1.2.3")
version < semver_rs.Version(2, 0, 0)  # True
semver_rs.VersionReq.parse("^1.2").matches(version)  # True
semver_rs.Version.parse("one")  # raises semver_rs.RustError
```

It reads what the crate offers, writes the code that connects it to Python, and builds it. Whatever can't work in Python is left out, and the rest still works. Before it says that it's done, it imports the new package in a clean Python process.

## What you need

- Python 3.10 or newer
- Rust 1.99 or 1.100, from [rustup.rs](https://rustup.rs)
- A linker, which Rust needs to build anything:
  - Windows: Build Tools for Visual Studio, with "Desktop development with C++"
  - macOS: `xcode-select --install`
  - Linux: a C compiler, for example `sudo apt install build-essential`

If something is missing, the tool says what to install. It never installs Rust for you.

> **Building a crate runs code from its authors on your computer**, just as `pip install` can. Only wrap crates you trust, and check the spelling of the name.

## Use

```console
$ rust2py-bindings regex               # newest version, installed as regex_rs
$ rust2py-bindings regex@1.13.2        # a certain version
$ rust2py-bindings ./my-crate          # a crate in a folder
$ rust2py-bindings uuid --features v4  # with an optional part of the crate
$ rust2py-bindings regex --why         # also list what was left out, and why
```

The package is installed next to the tool, so run it inside your virtual environment. With `uvx` or `pipx`, or with a system Python that doesn't allow it, you get a wheel in the current folder to install yourself.

## Start a project from a crate

`--project` writes a package for you to keep and build on, instead of installing one:

```console
$ rust2py-bindings fips203 --project mykem
$ pip install -e mykem
```

```
mykem/
  python/mykem/__init__.py     yours: what users import
  python/mykem/_native.pyi     generated: types and docs of the Rust part
  src/lib.rs                   generated: the Rust part
  Cargo.toml, pyproject.toml   yours
```

```python
from mykem import ml_kem_768

public, secret = ml_kem_768.KG.try_keygen()
shared, sealed = public.try_encaps()
assert secret.try_decaps(sealed) == shared
```

Write your own Python on top of `mykem._native` and change the files marked as yours as you like. Run the same command again for a new version of the crate: only the generated files change.

## What it looks like in Python

| Rust | Python |
|---|---|
| struct, and enum | class. `new` is the constructor, public fields are properties |
| enum variant | `Level.High`, or `Shape.Circle(2.0)` if it holds data |
| `Result` | the value, or a `RustError` |
| panic | `RustPanic`, which `except Exception` catches |
| `Option` | the value or `None` |
| `String`, `Vec<u8>`, `[u8; 32]` | `str`, `bytes`, `bytes` of exactly that length |
| `Vec`, `HashMap`, `HashSet`, tuple | `list`, `dict`, `set`, `tuple` |
| `Duration`, `SystemTime`, `PathBuf` | `timedelta`, `datetime`, `Path` |
| `Display`, `Debug`, `PartialEq`, `PartialOrd`, `Hash`, `Iterator` | `str()`, `repr()`, `==`, `<`, `hash()`, `for` |
| a random generator argument | filled in from the operating system |
| module | submodule |

Types and documentation come along, so editors and type checkers know the package. A name that Python reserves gets an underscore, such as `None_`.

Two things work differently from most Python code:

- Reading a property gives you a copy. `shape.center.x = 5` changes the copy and not the shape. Write `center = shape.center`, change it, then `shape.center = center`.
- A method that would use up its object in Rust works on a copy of it, so the object stays usable.

## When something goes wrong

Everything is an ordinary exception, and `except Exception` catches all of it. Python keeps running.

| What happened | Exception |
|---|---|
| an argument has the wrong type, or a date has no timezone | `TypeError` |
| a number is too large or too small | `OverflowError` |
| the type is right but the value isn't, such as 3 bytes for a key of 4 | `ValueError` |
| the same object is used twice in one call, or by two threads at once | `RuntimeError` |
| the Rust code reports an error | `RustError` |
| the Rust code returns something that Python can't hold, such as a date before 1970 | `RustError` |
| the Rust code panics | `RustPanic`, which is also a `RustError` |

The message names the argument and what it should be:

```python
>>> mycrate.resize(width=70000)
OverflowError: argument 'width' expects int (0 to 65535): number too large to fit in target type
```

So a wrong call and a failure in Rust can be told apart:

```python
try:
    version = semver_rs.Version.parse(text)
except semver_rs.RustError as error:
    print(f"Not a version: {error}")
```

A `RustError` also says which error it is, so you don't have to search its text:

- `error.kind` is the name of the variant if the crate's error is an enum, and for I/O errors a name such as `"NotFound"`. Otherwise it's `None`.
- `error.error` is the crate's own error object, with its fields and methods. It's `None` if Python can't hold it.
- `error.__cause__` is the error behind this one, if there is one. It's a `RustError` too, with its own `kind` and its own cause, but without an object.

An error that the crate passes on from another crate has no kind, unless it's an I/O error. One inside a catch-all type such as `anyhow::Error` has no cause either. Its message is all there is.

```python
except mycrate.RustError as error:
    if error.kind == "NotFound":
        ...
    elif isinstance(error.error, mycrate.LimitError):
        print("At most", error.error.limit)
    elif error.kind == "Io":
        print("Can't read it:", error.__cause__)
```

A `RustError` can be pickled, so it gets back from a worker process. Its `error` object stays behind.

The names come from the crate, and a new major version may rename them. The stubs list all of them, so a type checker such as mypy in strict mode points out a name that doesn't exist.

A few crashes can't become an exception, because Rust ends the whole process: running out of memory, endless recursion, and crates that abort on purpose.

## What it leaves out

Async functions, callbacks, functions that accept any type, types that borrow from other data (such as `regex::Match`), types from other crates, and `unsafe` functions. Some crates consist of nothing else. `tokio` is one, and the tool says so instead of giving you an empty package.

While Rust code runs, other Python threads wait. `SECURITY.md` has more to know before you wrap a crate that handles keys.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), also for how it works inside.

## License

MIT or Apache-2.0, at your option.
