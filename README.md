# rust2py-bindings

Turn a Rust crate into a Python package with one command. You don't need to
know Rust or have it installed.

This is early work and there is no command to run yet. What exists so far is
the part that sets up a private copy of Rust, and a linker if your computer
doesn't have one.

## Development

```console
$ uv sync
$ uv run pytest
```

The first test run downloads Rust (about 125 MB) into your user cache folder.
Your own Rust setup, if you have one, is left alone.

## License

MIT or Apache-2.0, at your option.
