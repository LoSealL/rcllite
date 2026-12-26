# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""tools/msg_codegen.py and wstring: the field is skipped, with a warning.

README.md, AGENTS.md and .agents/skills/msg-codegen/SKILL.md all promise that
unsupported ``wstring`` fields are skipped with a warning while the rest of
the definition still generates; these tests pin that behaviour for both the
plain and the bounded (``wstring<=N``) spelling.
"""

# Test names state the scenario.
# pylint: disable=missing-function-docstring

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_codegen() -> ModuleType:
    """tools/msg_codegen.py as a module; it sits outside any importable package."""
    path = _REPO_ROOT / "tools" / "msg_codegen.py"
    spec = importlib.util.spec_from_file_location("msg_codegen", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_CODEGEN = _load_codegen()


def _write_msg(tmp_path: Path, body: str) -> Path:
    """A my_pkg/msg/MyType.msg holding ``body``."""
    package_dir = tmp_path / "my_pkg" / "msg"
    package_dir.mkdir(parents=True)
    path = package_dir / "MyType.msg"
    path.write_text(body, encoding="utf-8")
    return path


def _generate(tmp_path: Path, msg: Path) -> tuple[Path, Path]:
    """Run the generator on ``msg``; return the header and the codecs module."""
    out = tmp_path / "out"
    py_out = tmp_path / "generated" / "my_types.py"
    assert (
        _CODEGEN.main([
            "--package",
            "my_pkg",
            "--output",
            str(out),
            "--py-out",
            str(py_out),
            "--files",
            str(msg),
        ])
        == 0
    )
    return out / "rcllite_types" / "my_pkg" / "my_type.hpp", py_out


@pytest.mark.parametrize(
    "declaration",
    ["wstring wide", "wstring<=8 wide"],
    ids=["plain", "bounded"],
)
def test_wstring_field_is_skipped_with_a_warning(tmp_path, capsys, declaration):
    msg = _write_msg(tmp_path, f"string label\nint32 count\n{declaration}\n")

    header_path, py_path = _generate(tmp_path, msg)
    header = header_path.read_text(encoding="utf-8")
    codecs = py_path.read_text(encoding="utf-8")

    # the supported fields still generate, in both languages
    assert "std::string label;" in header
    assert "int32_t count" in header
    assert '("label", "string"),' in codecs
    assert '("count", "int32"),' in codecs
    assert "label: str" in codecs
    assert "count: int" in codecs
    # ... and the wstring field is nowhere in them
    assert "wide" not in header
    assert "wide" not in codecs

    warning = capsys.readouterr().err
    assert "my_pkg/MyType" in warning
    assert "wide" in warning
