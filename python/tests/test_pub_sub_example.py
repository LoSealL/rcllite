# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""python/examples/pub_sub.py flag behavior against a stub pyrcllite (no DLL / DDS).

The example is loaded from the repository with importlib and driven with a
stub ``pyrcllite`` in ``sys.modules``, so nothing here touches the FFI
library, DDS or the network: every node, endpoint and publish the demo
performs is recorded and asserted on. The timing tests additionally swap the
example's ``time`` module for a virtual clock, so no test sleeps in real time.
"""

import importlib.util
import math
import sys
import time
import types
from dataclasses import dataclass
from pathlib import Path

import pytest

# Test names state the scenario; fixtures arrive as pytest-injected arguments.
# pylint: disable=missing-function-docstring,redefined-outer-name,unused-argument

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "pub_sub.py"

_EPS = 1e-9  # float slack when comparing a nap against the --duration window
# time.sleep() refuses a nap it cannot express with an OverflowError, at a
# platform dependent ceiling. FakeClock models a strict one (9.2e9 s, under
# 300 years) as its refusal point, so the example has to survive a platform
# that refuses long naps whatever the real ceiling is.
_PLATFORM_MAX_SLEEP = 9.2e9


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


class FakeClock:
    """Stand-in for the example's ``time`` module: an instant, virtual clock.

    ``monotonic()`` starts at zero and only moves when the example sleeps, so
    the streaming loop is deterministic and no test waits in real time. Every
    nap is recorded as ``(reading when asked, seconds)``; a nap longer than
    ``max_sleep`` raises OverflowError, the way ``time.sleep()`` refuses a
    value it cannot express.
    """

    def __init__(self, max_sleep: float = math.inf) -> None:
        self.now = 0.0
        self.max_sleep = max_sleep
        self.naps: list[tuple[float, float]] = []

    def monotonic(self) -> float:
        """Read the virtual clock; only ``sleep`` moves it."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Record the nap and move the clock instead of waiting."""
        if seconds > self.max_sleep:
            raise OverflowError("timestamp out of range for platform time_t")
        self.naps.append((self.now, seconds))
        self.now += seconds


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


@pytest.fixture
def run_on_fake_clock(load_example, monkeypatch):
    """Return a runner: argv in, (Recorder, FakeClock) out, on a virtual clock.

    The example's ``time`` module is swapped for a FakeClock, so ``main()``
    never waits in real time and every nap the streaming loop asks for is
    recorded instead of slept.
    """

    def run(*argv: str, max_sleep: float = math.inf) -> tuple[Recorder, FakeClock]:
        module, recorder = load_example(*argv)
        clock = FakeClock(max_sleep=max_sleep)
        monkeypatch.setattr(module, "time", clock)
        module.main()
        return recorder, clock

    return run


def _window_naps(clock: FakeClock, duration: float) -> list[tuple[float, float]]:
    """Naps the example asked for while still inside the --duration window."""
    return [(at, secs) for at, secs in clock.naps if at < duration]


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


@pytest.mark.parametrize("rate", ["1e300", "1e30", "1e18", "1000.001", "1001"])
def test_unhonorable_finite_rate_is_an_argument_error(
    load_example, monkeypatch, capsys, rate
):
    # issue #58: --rate 1e300 passed validation; 1.0 / 1e300 is ~0, so the nap
    # did nothing and the demo flooded the topic at write speed (526 samples
    # in a 0.3 s window). A finite rate the demo cannot honor must be rejected
    # like inf: a usage error (exit 2) before any node, endpoint or sample.
    module, recorder = load_example("--rate", rate, "--topic", "/t", "--duration", "0")
    # --duration 0 keeps a regression that slips past validation from
    # streaming the whole window at write speed; the virtual clock also makes
    # the latch demo's final sleep instant.
    monkeypatch.setattr(module, "time", FakeClock())
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a silent run
    captured = capsys.readouterr()
    assert "--rate" in captured.err  # the message names the offending flag
    assert "_positive_rate" not in captured.err  # no internal function name
    assert "positive rate" in captured.err.lower()  # says what is expected
    assert "1000" in captured.err  # the honored ceiling is visible
    assert "1 ms" in captured.err  # ... expressed as the minimum nap
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no endpoint announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.subscriptions == []
    assert recorder.published == []
    assert "published: [" not in captured.out
    assert "done: published" not in captured.out


@pytest.mark.parametrize("rate", ["1000", "1000.0", "2.0", "5", "0.5", "1e-6"])
def test_rate_up_to_the_ceiling_is_still_accepted(load_example, rate):
    # guard against over-fixing: the ceiling rejects only rates above 1000 Hz;
    # exactly 1000 Hz (1 ms nap) and ordinary or slow rates keep parsing
    module, _ = load_example("--rate", rate)
    assert math.isclose(module.parse_args().rate, float(rate))


def test_sub_hertz_rate_is_still_accepted(load_example):
    # guard against over-fixing: only 0 and negatives are invalid, a slow
    # (sub-1 Hz) or fractional rate must keep parsing
    module, _ = load_example("--rate", "0.5")
    assert 0.0 < module.parse_args().rate < 1.0


@pytest.mark.parametrize("duration", ["-1", "-0.5", "nan"])
def test_negative_or_nan_duration_is_an_argument_error(load_example, capsys, duration):
    # issue #57: --duration -1 and --duration nan were accepted and gave a
    # silent empty run: only the latch demo ran, "done: published 0" printed
    # and the process exited 0. Non-negative, finite-or-inf numbers only, and
    # it must be rejected as a usage error before any node or endpoint exists.
    module, recorder = load_example(
        "--duration", duration, "--topic", "/t", "--rate", "5"
    )
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a silent 0
    captured = capsys.readouterr()
    assert "--duration" in captured.err  # the message names the offending flag
    assert "non-negative duration" in captured.err.lower()
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no endpoint announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.subscriptions == []
    assert recorder.published == []
    assert "published: [" not in captured.out
    assert "done: published" not in captured.out


@pytest.mark.parametrize("duration", ["abc", "1x", "", "2 s"])
def test_non_numeric_duration_error_hides_internal_type_name(
    load_example, capsys, duration
):
    # issue #57: like --rate (#45), a non-numeric --duration must name the flag
    # and say what is expected, without leaking the private type callable.
    module, recorder = load_example(
        "--duration", duration, "--topic", "/t", "--rate", "5"
    )
    with pytest.raises(SystemExit) as excinfo:
        module.main()

    assert excinfo.value.code == 2  # argparse usage error, not a crash (1)
    captured = capsys.readouterr()
    assert "--duration" in captured.err  # the message names the offending flag
    assert "_non_negative_duration" not in captured.err  # no internal name
    assert "non-negative duration" in captured.err.lower()  # says what is expected
    assert "Traceback" not in captured.err

    # rejected up front: no node brought up, no endpoint announced, nothing sent
    assert recorder.nodes == []
    assert recorder.publishers == []
    assert recorder.subscriptions == []
    assert recorder.published == []
    assert "published: [" not in captured.out
    assert "done: published" not in captured.out


def test_zero_duration_is_still_accepted(run_on_fake_clock, capsys):
    # guard against over-fixing: only negative and nan windows are invalid; a
    # zero-length streaming window stays usable and the latch demo still runs
    recorder, _ = run_on_fake_clock("--duration", "0", "--topic", "/t")
    assert recorder.publishers == [("py_talker", "/t"), ("py_talker", "/t_latched")]
    assert recorder.published == [("/t_latched", "latched at #0")]
    assert "done: published 0," in capsys.readouterr().out


def test_positive_duration_still_streams(run_on_fake_clock):
    # guard against over-fixing: a normal --duration keeps streaming samples
    recorder, clock = run_on_fake_clock(
        "--duration", "0.5", "--rate", "2", "--topic", "/t"
    )
    sent = [data for topic, data in recorder.published if topic == "/t"]
    assert sent == ["hello from pyrcllite #0"]
    assert _window_naps(clock, 0.5)


@pytest.mark.parametrize(
    ("rate", "duration"),
    [
        ("0.1", "0.5"),  # issue #53: streamed for 10 s instead of 0.5 s
        ("0.05", "0.3"),  # ... and was still napping at a 5 s timeout
        ("1e-6", "0.2"),  # one nap of a million seconds
        ("1e-300", "0.2"),  # time.sleep(1e300) raises OverflowError
        ("1e-320", "0.2"),  # the period itself overflows to inf
        ("5", "0.1"),  # a normal rate, but one period is past the window
    ],
)
def test_stream_never_naps_past_the_duration_window(run_on_fake_clock, rate, duration):
    # issue #53: the loop slept a whole period after the window had closed, so
    # --rate 0.1 --duration 0.5 took 13.5 s to finish and --rate 1e-300 died
    # with an OverflowError traceback. A nap has to fit in what --duration
    # has left, whatever the rate is.
    window = float(duration)
    recorder, clock = run_on_fake_clock(
        "--rate", rate, "--duration", duration, "--topic", "/t"
    )
    naps = _window_naps(clock, window)
    assert naps, "the streaming loop never napped inside the window"
    over = [(at, secs) for at, secs in naps if at + secs > window + _EPS]
    assert not over, f"naps that ran past the --duration deadline: {over}"
    assert recorder.published  # it still streamed before the latch demo


@pytest.mark.parametrize(
    ("rate", "duration", "samples"), [("2", "1.0", 2), ("0.5", "1.0", 1)]
)
def test_rate_still_sets_the_publish_period(run_on_fake_clock, rate, duration, samples):
    # guard against over-fixing: clamping a nap to the window must not stretch
    # or shrink a period that already fits in it
    recorder, _ = run_on_fake_clock(
        "--rate", rate, "--duration", duration, "--topic", "/t"
    )
    sent = [data for topic, data in recorder.published if topic == "/t"]
    assert len(sent) == samples


@pytest.mark.parametrize("duration", ["1e300", "inf"])
def test_unrepresentable_window_ends_the_stream_instead_of_crashing(
    run_on_fake_clock, capsys, duration
):
    # issue #53: with the nap clamped to the window, a window that is itself
    # out of range for time.sleep() (--duration 1e300 / inf) still reached it.
    # No rate that passed validation may end the demo in an OverflowError.
    recorder, _ = run_on_fake_clock(
        "--rate",
        "1e-300",
        "--duration",
        duration,
        "--topic",
        "/t",
        max_sleep=_PLATFORM_MAX_SLEEP,
    )
    assert recorder.published  # it streamed what it could
    assert "done: published 1," in capsys.readouterr().out
