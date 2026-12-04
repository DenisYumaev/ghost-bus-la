"""Suite-wide pytest hooks."""

import os
from collections.abc import Generator
from typing import Any

import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Generator[None, Any, None]:
    """With Postgres configured (make test-integration), a skipped test is a failure.

    That run enforces the coverage floor, and it sits about 11 points above the floor: a
    block of tests could start skipping and the gate would still pass. An expected failure
    (xfail) also reports as skipped and is left alone.
    """
    outcome = yield
    report = outcome.get_result()
    gated = bool(os.environ.get("GHOSTBUS_TEST_DATABASE_URL"))
    if gated and report.skipped and not hasattr(report, "wasxfail"):
        report.outcome = "failed"
        report.longrepr = f"skipped in the gated run, which must run every test: {report.longrepr}"
