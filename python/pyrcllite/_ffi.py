# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""Locate and load the rcllite FFI shared library (//src/ffi:rcllite_ffi).

The library is built with Bazel and loaded through :mod:`tvm_ffi`.  It is
looked up in this order:

1. ``$RCLLITE_FFI_LIB`` — explicit path to the shared library.
2. ``<pyrcllite>/_native/`` — the copy bundled in platform wheels; in a
   checkout, ``bazelisk build //src/ffi:bundle`` puts it there (or
   ``@rcllite//src/ffi:bundle`` from a consuming workspace).
3. the current working directory.

On Windows the library's own directory is registered as a DLL search
directory first, so the runtime DLL staged next to it (tvm_ffi) resolves.
"""

from __future__ import annotations

import os
import sys
from functools import cache
from pathlib import Path

import tvm_ffi


def _candidates() -> list[Path]:
    lib_name = "rcllite_ffi.dll" if sys.platform == "win32" else "librcllite_ffi.so"
    candidates = []
    env = os.environ.get("RCLLITE_FFI_LIB")
    if env:
        candidates.append(Path(env))
    candidates += [
        Path(__file__).resolve().parent / "_native" / lib_name,
        Path.cwd() / lib_name,
    ]
    return candidates


def _load() -> tvm_ffi.Module:
    errors = []
    for candidate in _candidates():
        if not candidate.is_file():
            errors.append(f"not found: {candidate}")
            continue
        if sys.platform == "win32":
            # Resolve the runtime DLL (tvm_ffi) staged next to the FFI
            # library by //src/ffi:bundle.
            os.add_dll_directory(str(candidate.parent))
        try:
            return tvm_ffi.load_module(str(candidate))
        except Exception as exc:  # pylint: disable=broad-exception-caught
            # Any load failure (missing export, bad ABI, DLL deps) just moves
            # the search on to the next candidate, keeping the reason.
            errors.append(f"failed to load {candidate}: {exc}")
    raise ImportError(
        "rcllite FFI library not found; build it with "
        "`bazelisk build //src/ffi:bundle` (or `@rcllite//src/ffi:bundle` "
        "from a consuming workspace) or point RCLLITE_FFI_LIB at it. "
        "Tried: " + "; ".join(errors)
    )


@cache
def ffi() -> tvm_ffi.Module:
    """Return the loaded FFI module (loading it on first call)."""
    return _load()
