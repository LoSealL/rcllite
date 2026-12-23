# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""FFI library lookup order: $RCLLITE_FFI_LIB, the bundled _native/ copy, cwd."""

# Test names state the scenario.
# pylint: disable=missing-function-docstring

import sys
from pathlib import Path

from pyrcllite import _ffi

_LIB_NAME = "rcllite_ffi.dll" if sys.platform == "win32" else "librcllite_ffi.so"


def test_bundled_copy_comes_before_cwd(monkeypatch, tmp_path):
    monkeypatch.delenv("RCLLITE_FFI_LIB", raising=False)
    monkeypatch.chdir(tmp_path)
    package_root = Path(_ffi.__file__).resolve().parent
    assert _ffi._candidates() == [  # pylint: disable=protected-access
        package_root / "_native" / _LIB_NAME,
        Path.cwd() / _LIB_NAME,
    ]


def test_env_var_comes_first(monkeypatch, tmp_path):
    explicit = tmp_path / "elsewhere" / _LIB_NAME
    monkeypatch.setenv("RCLLITE_FFI_LIB", str(explicit))
    candidates = _ffi._candidates()  # pylint: disable=protected-access
    assert candidates[0] == explicit
    assert candidates[1] == Path(_ffi.__file__).resolve().parent / "_native" / _LIB_NAME
