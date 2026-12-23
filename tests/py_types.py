# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""Keep python/pyrcllite/_types.py equal to its generation.

``bazelisk test //tests:py_types_up_to_date`` regenerates the module from
the pinned upstream .msg files (//python/pyrcllite:types_sources) and fails
on any difference; ``bazelisk run //tests:py_types_update`` rewrites the
committed file instead.  BUILD.bazel supplies the arguments; the paths are
``$(rlocationpaths)`` values, i.e. relative to the runfiles root.
"""

import argparse
import difflib
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

from python import runfiles


def _locate(rf: runfiles.Runfiles, path: str) -> str:
    """Map a ``$(rlocationpaths)`` value to a file on disk.

    The paths already name canonical repositories, so no apparent-to-canonical
    lookup is needed; saying so also skips the library's caller detection,
    which raises for a script run from the execroot under manifest-only
    runfiles (the Linux default).
    """
    located = rf.Rlocation(path, source_repo="")
    if located is None:
        sys.exit(f"not in the runfiles tree: {path}")
    return located


def _codegen(rf: runfiles.Runfiles, path: str) -> ModuleType:
    """tools/msg_codegen.py as a module; it sits outside any importable package."""
    spec = importlib.util.spec_from_file_location("msg_codegen", _locate(rf, path))
    if spec is None or spec.loader is None:
        sys.exit(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    """Regenerate the module and compare or write it, as the mode asks."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--expect", metavar="RUNFILES_PATH")
    mode.add_argument("--write", metavar="WORKSPACE_PATH")
    parser.add_argument("--codegen", required=True, help="tools/msg_codegen.py")
    parser.add_argument("--msgs", nargs="+", required=True, help=".msg sources")
    args = parser.parse_args()

    rf = runfiles.Create()
    sources = [_locate(rf, msg) for msg in args.msgs]
    expected = _codegen(rf, args.codegen).generate_python(sources)

    if args.write:
        out = Path(os.environ["BUILD_WORKSPACE_DIRECTORY"]) / args.write
        out.write_text(expected, encoding="utf-8", newline="\n")
        print(f"updated {out}")
        return 0

    # universal newlines: autocrlf checkouts carry CRLF, the generator writes LF
    committed = Path(_locate(rf, args.expect)).read_text(encoding="utf-8")
    if committed == expected:
        return 0
    diff = difflib.unified_diff(
        committed.splitlines(),
        expected.splitlines(),
        args.expect,
        "regenerated",
        lineterm="",
    )
    print(
        f"{args.expect} differs from its .msg sources; "
        "run `bazelisk run //tests:py_types_update`:\n" + "\n".join(diff)
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
