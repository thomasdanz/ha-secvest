"""The integration uses nothing Home Assistant has deprecated (#231).

Deprecated calls are caught in every test by `no_deprecated_calls` in
conftest.py; deprecated names are only reported when they are imported,
which happens once per run, so they are looked up here.
"""

import ast
import importlib
from pathlib import Path

import pytest

INTEGRATION = Path(__file__).parent.parent / "custom_components/secvest"


@pytest.mark.parametrize(
    "path",
    sorted(INTEGRATION.rglob("*.py")),
    ids=lambda path: str(path.relative_to(INTEGRATION)),
)
def test_no_deprecated_names(path: Path) -> None:
    """Home Assistant marks a deprecated name X with _DEPRECATED_X."""
    deprecated = [
        f"{node.module}.{alias.name}"
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.ImportFrom)
        and node.module
        and node.module.startswith("homeassistant")
        for alias in node.names
        if hasattr(importlib.import_module(node.module), f"_DEPRECATED_{alias.name}")
    ]
    assert not deprecated
