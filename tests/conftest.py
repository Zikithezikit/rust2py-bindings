import os
from pathlib import Path

import pytest

from rust2py_bindings import project


@pytest.fixture(scope="session", autouse=True)
def _shared_target(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Compile the dependencies that every package shares only once."""
    folder = os.environ.get("TEST_TARGET_DIR") or tmp_path_factory.mktemp("target")
    project.target_folder = lambda _: Path(folder)
