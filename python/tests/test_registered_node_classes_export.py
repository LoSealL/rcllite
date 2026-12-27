# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""Top-level export of registered_node_classes (no DLL / DDS needed).

python/README.md and the python-dev skill both document
``pyrcllite.registered_node_classes()`` as callable at the package top
level.  These tests pin that the name really is re-exported from
:mod:`pyrcllite.executor` — and that it is the very same function object,
so the documented call and ``from pyrcllite.executor import ...`` cannot
drift apart.
"""

# Test names state the scenario.
# pylint: disable=missing-function-docstring

import pyrcllite
from pyrcllite import executor as executor_mod


def test_registered_node_classes_is_exported_at_top_level():
    # hasattr + identity only: never call it here, that would need the FFI
    # shared library (the call path is covered separately below).
    assert hasattr(pyrcllite, "registered_node_classes")
    assert pyrcllite.registered_node_classes is executor_mod.registered_node_classes
    assert "registered_node_classes" in pyrcllite.__all__


def test_top_level_export_reads_the_registry(monkeypatch):
    # The exported name is the executor function, so patching the executor's
    # ffi accessor is enough to exercise the documented call path.
    class FakeFFI:
        """Stands in for the loaded FFI module."""

        def graph_exec_registered_nodes(self):
            return '["my::MyTalker"]'

    # the accessor is called as ffi(), so the class itself is the stub
    monkeypatch.setattr(executor_mod, "ffi", FakeFFI)
    assert pyrcllite.registered_node_classes() == ["my::MyTalker"]
