from __future__ import annotations

import os

import pytest


def pytest_collection_modifyitems(config, items):
    if os.environ.get("PAIRBENCH_DOCKER_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="set PAIRBENCH_DOCKER_TESTS=1 to run the Docker test")
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)
