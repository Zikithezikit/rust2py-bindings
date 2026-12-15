# Security policy

## Supported versions

The newest release gets security fixes.

## Reporting a vulnerability

Please don't open a public issue. Use GitHub's private reporting:

> <https://github.com/Zikithezikit/rust2py-bindings/security/advisories/new>

Say what an attacker can do, which version you used, and how to reproduce it. This is a small project, so expect an answer within a few days and not within hours. You will be credited in the advisory unless you prefer otherwise.

## What to expect from the tool

**Building a crate runs its code.** Rust crates can run programs while they are compiled, with all the rights you have. This tool says so before it builds something from crates.io, but it can't make it safe. Treat `rust2py-bindings some-crate` like `pip install some-package`: only use names you trust, and check the spelling. For anything else, use a container or a virtual machine.

In scope:

- running code from anywhere but the crate, its dependencies and the tools you installed, for example from the current folder or a shared temporary folder
- writing or deleting files outside the package, the project folder and the tool's own temporary files
- generated packages that crash Python or corrupt memory without the crate being at fault
- generated packages that do something else than the crate's function of that name

Out of scope:

- what a malicious crate does while it is built or used
- bugs in the crate itself, or in Rust, PyO3 and maturin. Please report those to their authors.

## What generated packages do and don't do

- They contain no `unsafe` code of ours, and `unsafe` functions of the crate are left out.
- A Rust panic becomes an ordinary exception. Running out of stack or memory, or a crate that ends the process, still ends Python.
- **Secrets are copied.** A key that goes into or out of Rust becomes a Python `bytes` object, which can't be wiped. Printing an object shows what the crate's `Debug` shows, and for some crates that includes key material. If that matters to you, start from `--project` and write that part by hand.
- They hold Python's global lock while Rust code runs, so other threads wait.

## Findings log

Problems found in this code and what was done about them.

| Date | Found | Severity | Resolution |
|---|---|---|---|
| 2026-12-15 | Builds ran below `/tmp`. Cargo reads `.cargo/config.toml` from every folder above, and that file can name a program to run. Another user of the same Linux computer could have put one in `/tmp`. Reproduced. | High on shared computers | Builds run in a folder only the user can write to. Fixed before the first release. |
| 2026-12-15 | `cargo`, `rustc` and `uv` were started by name. Windows looks in the current folder first, which could be a downloaded crate with its own `cargo.exe`. Found by reading, not reproduced. | Medium on Windows | Only full paths from `PATH` are used. Fixed before the first release. |
| 2026-12-15 | Source archives built on a developer's computer included local files that git ignores through `.git/info/exclude`. | Low | The archive has a list of what goes in. Fixed before the first release. |
