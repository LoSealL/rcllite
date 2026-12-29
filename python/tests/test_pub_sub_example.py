# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""python/examples/pub_sub.py flag behavior against a stub pyrcllite (no DLL / DDS).

The example is loaded from the repository with importlib and driven with a
stub ``pyrcllite`` in ``sys.modules``, so nothing here touches the FFI
library, DDS or the network: every node, endpoint and publish the demo
performs is recorded and asserted on.
"""

import importlib.util
import sys
import time
import types
from dataclasses import dataclass
from pathlib import Path

import pytest

# Test names state the scenario; fixtures arrive as pytest-injected arguments.
# pylint: disable=missing-function-docstring,redefined-outer-name,unused-argument

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "pub_sub.py"


@dataclass
class FakeString:
    """Stand-in for pyrcllite.String (the demo only touches ``data``)."""

    data: str = ""


class FakeQoS:
    """Stand-in for pyrcllite.QoS."""

    def __init__(self, label: str = "default") -> None:
        self.label = label

    @classmethod
    def latched(cls) -> "FakeQoS":
        """Transient-local profile used by the latch demo."""
        return cls("latched")


class Recorder:
    """Everything the example did: nodes, endpoints and published samples."""

    def __init__(self) -> None:
        self.nodes: list[str] = []
        self.destroyed: list[str] = []
        self.publishers: list[tuple[str, str]] = []  # (node, topic)
        self.subscriptions: list[tuple[str, str]] = []  # (node, topic)
        self.published: list[tuple[str, str]] = []  # (topic, data)


class FakePublisher:
    """Publisher stub recording every sample written to its topic."""

    def __init__(self, recorder: Recorder, topic: str) -> None:
        self._recorder = recorder
        self.topic = topic

    def publish(self, msg: FakeString) -> None:
        """Record one sample; no serialization happens."""
        self._recorder.published.append((self.topic, msg.data))


@dataclass
class FakeSubscription:
    """Subscription stub; the recorder already holds the topic."""

    topic: str


class FakeNode:
    """Node stub: records endpoints and never dispatches a callback."""

    def __init__(self, recorder: Recorder, name: str) -> None:
        self._recorder = recorder
        self.name = name
        recorder.nodes.append(name)

    def create_publisher(
        self, msg_type: type, topic: str, qos: FakeQoS | None = None
    ) -> FakePublisher:
        """Record the endpoint and hand back a recording publisher."""
        self._recorder.publishers.append((self.name, topic))
        return FakePublisher(self._recorder, topic)

    def create_subscription(
        self,
        msg_type: type,
        topic: str,
        callback: object,
        qos: FakeQoS | None = None,
    ) -> FakeSubscription:
        """Record the endpoint; the callback is never invoked."""
        self._recorder.subscriptions.append((self.name, topic))
        return FakeSubscription(topic)

    def spin_once(self, timeout_ms: int | None = None) -> bool:
        """Yield instead of blocking, so the spinner thread is not a hot loop."""
        time.sleep(0.001)
        return False

    def destroy(self) -> None:
        """Record the teardown."""
        self._recorder.destroyed.append(self.name)


def _stub_pyrcllite(recorder: Recorder) -> types.ModuleType:
    """Build the pyrcllite stand-in the example imports."""
    module = types.ModuleType("pyrcllite")

    def node(name: str) -> FakeNode:
        return FakeNode(recorder, name)

    module.__dict__.update({"Node": node, "String": FakeString, "QoS": FakeQoS})
    return module


def _load_example(monkeypatch, argv: tuple[str, ...]):
    """Import the example against a fresh stub pyrcllite.

    Returns the loaded module plus the Recorder that captures whatever
    ``main()`` goes on to do — handing both back lets a test assert on the
    recorder even when ``main()`` never returns.
    """
    recorder = Recorder()
    monkeypatch.setitem(sys.modules, "pyrcllite", _stub_pyrcllite(recorder))
    monkeypatch.setattr(sys, "argv", ["pub_sub.py", *argv])
    spec = importlib.util.spec_from_file_location("pub_sub_example", _EXAMPLE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, recorder


@pytest.fixture
def load_example(monkeypatch):
    """Return a loader: argv in, (example module, Recorder) out."""

    def load(*argv: str):
        return _load_example(monkeypatch, argv)

    return load


@pytest.fixture
def run_example(load_example):
    """Return a runner: argv in, Recorder of what the example did out."""

    def run(*argv: str) -> Recorder:
        module, recorder = load_example(*argv)
        module.main()
        return recorder

    return run


def test_sub_only_creates_no_publisher_and_publishes_nothing(run_example, capsys):
    # issue #25: --sub-only still brought up py_talker and streamed its own
    # Strings into the very topic it was asked to only subscribe to.
    recorder = run_example(
        "--sub-only", "--topic", "/t", "--duration", "0.2", "--rate", "1"
    )
    assert recorder.publishers == []  # no writer announced on the peer topic
    assert recorder.published == []  # nothing injected into it
    assert "py_talker" not in recorder.nodes
    # it does listen on the requested topic, and only on that one
    assert recorder.subscriptions == [("py_listener", "/t")]
    out = capsys.readouterr().out
    assert "published: [" not in out
    assert "done: published 0," in out


def test_default_mode_still_publishes(run_example):
    # guard against over-fixing: the self-contained demo keeps both nodes
    recorder = run_example("--topic", "/t", "--duration", "0.1", "--rate", "5")
    assert recorder.nodes == ["py_listener", "py_talker"]
    assert recorder.publishers == [("py_talker", "/t"), ("py_talker", "/t_latched")]
    assert [data for topic, data in recorder.published if topic == "/t"]


def test_pub_only_creates_no_subscription(run_example):
    recorder = run_example(
        "--pub-only", "--topic", "/t", "--duration", "0.1", "--rate", "5"
    )
    assert recorder.nodes == ["py_talker"]
    assert recorder.subscriptions == []
    assert recorder.published


def test_pub_only_with_sub_only_is_an_argument_error(load_example, capsys):
    # issue #46: --sub-only --pub-only cancelled each other out -- both nodes
    # were skipped, so the demo silently neither published nor subscribed and
    # still exited 0. The two switches are mutually exclusive: that has to be
    # a plain argparse usage error (exit 2) raised before anything runs.
    module, recorder = load_example(
        "--sub-only",
        "--pub-only",
        "--topic",
        "/both",
        "--duration",
        "0.2",
        "--rate",
        "5",
    )
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a silent 0
    captured = capsys.readouterr()
    assert "--sub-only" in captured.err  # the message names both switches
    assert "--pub-only" in captured.err
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no endpoint announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.subscriptions == []
    assert recorder.published == []
    assert "published: [" not in captured.out
    assert "done: published" not in captured.out


@pytest.mark.parametrize("rate", ["0", "-1", "-0.5", "nan"])
def test_non_positive_rate_is_an_argument_error(load_example, capsys, rate):
    # issue #40: --rate 0 published one sample and then died with a
    # ZeroDivisionError traceback, --rate -1 with a ValueError one; both must
    # be plain argparse usage errors (exit 2) raised before anything runs.
    module, recorder = load_example(
        "--rate", rate, "--topic", "/t", "--duration", "0.2"
    )
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a crash (1)
    captured = capsys.readouterr()
    assert "--rate" in captured.err  # the message names the offending flag
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no writer announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.published == []
    assert "published: [" not in captured.out


@pytest.mark.parametrize("rate", ["inf", "-inf"])
def test_non_finite_rate_is_an_argument_error(load_example, capsys, rate):
    # issue #44: --rate inf passed the positivity check, and time.sleep(1.0/inf)
    # is sleep(0) -- the publish loop degenerated into a busy loop that pushed
    # thousands of samples in a tenth of a second. -inf was already caught by
    # the <= 0 branch; it stays here as a guard. "--rate=<value>" is used
    # because a bare "-inf" argv token would be taken for an option by argparse.
    module, recorder = load_example(
        f"--rate={rate}", "--topic", "/t", "--duration", "0.05"
    )
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a crash (1)
    captured = capsys.readouterr()
    assert "--rate" in captured.err  # the message names the offending flag
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no writer announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.published == []
    assert "published: [" not in captured.out


@pytest.mark.parametrize("rate", ["abc", "1x", "", "2 Hz"])
def test_non_numeric_rate_error_hides_internal_type_name(load_example, capsys, rate):
    # issue #45: --rate abc died with "invalid _positive_rate value: 'abc'",
    # i.e. argparse leaked the private type callable's name into the user
    # facing usage error. The message must name the flag and say what a valid
    # value is, without exposing implementation detail.
    module, recorder = load_example(
        "--rate", rate, "--topic", "/t", "--duration", "0.05"
    )
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a crash (1)
    captured = capsys.readouterr()
    assert "--rate" in captured.err  # the message names the offending flag
    assert "_positive_rate" not in captured.err  # no internal function name
    assert "positive rate" in captured.err.lower()  # says what is expected
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no writer announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.published == []
    assert "published: [" not in captured.out


def test_sub_hertz_rate_is_still_accepted(load_example):
    # guard against over-fixing: only 0 and negatives are invalid, a slow
    # (sub-1 Hz) or fractional rate must keep parsing
    module, _ = load_example("--rate", "0.5")
    assert 0.0 < module.parse_args().rate < 1.0
