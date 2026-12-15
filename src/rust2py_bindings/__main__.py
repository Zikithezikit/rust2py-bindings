"""Lets ``python -m rust2py_bindings`` work like the command."""

import sys

from rust2py_bindings.cli import main

sys.exit(main())
