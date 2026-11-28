from __future__ import annotations

from pathlib import Path

import pytest

from oomrank.synth import Scenario, generate


def pytest_configure(config: pytest.Config) -> None:
    # --basetemp=.tmp/pytest (pyproject addopts) needs its parent to exist; a fresh clone has none.
    basetemp = config.option.basetemp
    if basetemp is not None:
        Path(basetemp).parent.mkdir(parents=True, exist_ok=True)


@pytest.fixture(scope="session")
def scenario() -> Scenario:
    return generate(21)
