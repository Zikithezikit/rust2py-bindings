# rust2py-bindings

Turn a Rust crate into a Python package with one command. You don't need to
know Rust.

This is early work and there is no command to run yet.

## Requirements

- Python 3.10 or newer
- Rust 1.99 or 1.100, from [rustup.rs](https://rustup.rs)
- A linker, which Rust needs to build anything:
  - Windows: Build Tools for Visual Studio, with "Desktop development with C++"
  - macOS: `xcode-select --install`
  - Linux: a C compiler, for example `sudo apt install build-essential`

## Development

```console
$ uv sync
$ uv run pytest
```

## License

MIT or Apache-2.0, at your option.
