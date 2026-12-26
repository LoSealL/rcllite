# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""GraphMonitor.save: `dot` must work with the `graph` extra alone.

Regression test for issue #26: `python -m pyrcllite -f dot` failed with
`ImportError: requires pygraphviz` even after `pip install -e ".[graph]"`,
because networkx delegates DOT writing to pygraphviz — which the extra does
not declare (and cannot, without dragging in a Graphviz installation).
"""

# Test names state the scenario.
# pylint: disable=missing-function-docstring

import re
import sys
from typing import Any

import pytest

from pyrcllite.graph import GraphMonitor

networkx = pytest.importorskip("networkx")

SNAPSHOT: dict[str, Any] = {
    "nodes": [
        {"name": "/talker", "source": "discovery"},
        {"name": "/listener", "source": "user_data"},
        {"name": "/server", "source": "anonymous"},
    ],
    "edges": [
        {
            "source": "/talker",
            "target": "/listener",
            "topic": "/chatter",
            "kind": "topic",
        },
        {
            "source": "/listener",
            "target": "/server",
            "topic": "/add_two_ints",
            "kind": "service",
        },
    ],
}


class StubMonitor(GraphMonitor):
    """A GraphMonitor with a fixed snapshot: no FFI library, no DDS."""

    def __init__(self, snapshot: dict[str, Any]) -> None:
        # GraphMonitor.__init__ loads the FFI library; snapshot() is all save()
        # needs, so the real constructor is deliberately skipped.
        # pylint: disable=super-init-not-called
        self._snap = snapshot

    def snapshot(self) -> dict[str, Any]:
        return self._snap


_QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')
# a statement is `id`, `id [attrs]` or `id -> id [attrs]` (ids blanked out)
_STATEMENT = re.compile(r'\s*""(?:\s*->\s*"")?(?:\s*\[[^\]]*\])?\s*')


def _mask(dot: str) -> str:
    """Blank quoted ids so structural checks see no payload."""
    return _QUOTED.sub('""', dot)


def _assert_valid_dot(dot: str) -> None:
    """Assert what a DOT parser needs: header, balanced braces, `;`-ended."""
    masked = _mask(dot)
    assert masked.lstrip().startswith("digraph {"), dot
    assert masked.count("{") == masked.count("}") == 1, dot
    body = masked[masked.index("{") + 1 : masked.rindex("}")]
    assert body.strip().endswith(";"), dot
    statements = [s for s in body.split(";") if s.strip()]
    assert statements, dot
    for statement in statements:
        assert _STATEMENT.fullmatch(statement), statement


def _edge(dot: str, source: str, target: str) -> str:
    """Return the statement connecting ``source`` to ``target``."""
    match = re.search(rf'"{re.escape(source)}"\s*->\s*"{re.escape(target)}"[^;]*;', dot)
    assert match, f"no edge {source} -> {target} in:\n{dot}"
    return match.group()


def _has_attr(statement: str, name: str, value: str) -> bool:
    """True if ``statement`` sets attribute ``name`` to the quoted ``value``."""
    return re.search(rf'"?{name}"?\s*=\s*"{re.escape(value)}"', statement) is not None


def test_dot_needs_only_networkx(tmp_path):
    out = StubMonitor(SNAPSHOT).save(tmp_path / "g.dot", fmt="dot")
    dot = out.read_text(encoding="utf-8")
    _assert_valid_dot(dot)
    # node ids are not bare DOT identifiers, so they must be quoted
    for node in SNAPSHOT["nodes"]:
        assert f'"{node["name"]}"' in dot
        assert re.search(
            rf'"{re.escape(node["name"])}"\s*\[[^\]]*"{node["source"]}"', dot
        ), dot
    for edge in SNAPSHOT["edges"]:
        statement = _edge(dot, edge["source"], edge["target"])
        assert _has_attr(statement, "topic", edge["topic"]), statement
        assert _has_attr(statement, "kind", edge["kind"]), statement
    # the graph extra is networkx only: nothing may pull a Graphviz binding in
    assert "pygraphviz" not in sys.modules
    assert "pydot" not in sys.modules


def test_dot_escapes_quotes_and_backslashes(tmp_path):
    snapshot = {
        "nodes": [
            {"name": '/weird "node"', "source": "discovery"},
            {"name": "/other", "source": "discovery"},
        ],
        "edges": [
            {
                "source": '/weird "node"',
                "target": "/other",
                "topic": "back\\slash",
                "kind": "topic",
            }
        ],
    }
    out = StubMonitor(snapshot).save(tmp_path / "g.dot", fmt="dot")
    dot = out.read_text(encoding="utf-8")
    assert r'"/weird \"node\""' in dot, dot
    assert r"back\\slash" in dot, dot
    _assert_valid_dot(dot)


def test_graphml_and_gexf_unchanged(tmp_path):
    monitor = StubMonitor(SNAPSHOT)
    names = {node["name"] for node in SNAPSHOT["nodes"]}

    graphml = networkx.read_graphml(monitor.save(tmp_path / "g.graphml", fmt="graphml"))
    assert set(graphml.nodes) == names
    assert graphml.nodes["/talker"]["source"] == "discovery"
    assert graphml.edges["/talker", "/listener"] == {
        "topic": "/chatter",
        "kind": "topic",
    }

    gexf = networkx.read_gexf(monitor.save(tmp_path / "g.gexf", fmt="gexf"))
    assert set(gexf.nodes) == names
    assert gexf.nodes["/talker"]["source"] == "discovery"
    assert gexf.edges["/listener", "/server"]["topic"] == "/add_two_ints"
    assert gexf.edges["/listener", "/server"]["kind"] == "service"


def test_unknown_format_still_rejected(tmp_path):
    with pytest.raises(ValueError):
        StubMonitor(SNAPSHOT).save(tmp_path / "g.txt", fmt="graphviz")
