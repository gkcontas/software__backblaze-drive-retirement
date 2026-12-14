"""Show the failed check without publishing fixture data or database messages."""
import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    if report.failed and call.excinfo is not None:
        # Only explicit, fixed diagnostics are safe. Assertions, subprocess
        # errors and tracebacks can all include complete private rows.
        reason = "check failed"
        if call.excinfo.errisinstance(pytest.fail.Exception):
            reason = str(call.excinfo.value)
        report.longrepr = f"{item.nodeid} ({call.when}): {reason}"
        report.sections.clear()
