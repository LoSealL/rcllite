# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""Typed pub/sub demo: a python talker and listener exchanging std_msgs/String.

Build the FFI library first: bazelisk build //src/ffi:rcllite_ffi
Run from the repository root: python python/examples/pub_sub.py [--duration SECONDS]

The default run is self-contained: one process hosts both nodes, streams
Strings through DDS loopback, then replays the transient-local latch demo
(publish first, subscribe later — the late joiner still gets the sample).

Interop: point it at an existing String topic to cross language lines, e.g.
with stellaporta's native nodes

    python python/examples/pub_sub.py --sub-only --topic /stlp_talk
    python python/examples/pub_sub.py --pub-only --topic /stlp_talk

or with any ROS 2 / rcllite C++ talker-listener pair on the same domain.
For an all-TCP topology add e.g. --port 7606 --peer 127.0.0.1:7601.
"""

import argparse
import math
import threading
import time

import pyrcllite

# The streaming loop publishes one sample per 1 / rate seconds. A nap shorter
# than 1 ms cannot be honored in practice: 1.0 / 1e300 collapses to ~0, so the
# loop degenerates into flooding the topic at write speed (issue #58). Rates
# above 1000 Hz (nap < 1 ms) are rejected instead.
_MAX_RATE_HZ = 1000.0


def _positive_rate(value: str) -> float:
    """argparse type for --rate: a publish rate in Hz, strictly positive."""
    try:
        rate = float(value)
    except ValueError:
        # let argparse report what a valid value is instead of leaking this
        # function's name ("invalid _positive_rate value: 'abc'")
        raise argparse.ArgumentTypeError(
            f"must be a positive rate in Hz (got {value!r})"
        ) from None
    # non-finite rates are no positive rates either: inf would turn the
    # time.sleep below into sleep(0) (busy loop), nan would crash it
    if not math.isfinite(rate) or rate <= 0.0:
        raise argparse.ArgumentTypeError(f"must be a positive rate in Hz (got {value})")
    # a huge but finite rate is just as unhonorable: 1.0 / 1e300 is ~0, so the
    # nap does nothing. Reject anything whose period would fall under 1 ms.
    if rate > _MAX_RATE_HZ:
        raise argparse.ArgumentTypeError(
            "must be a positive rate in Hz the demo can honor "
            f"(nap >= 1 ms, at most {_MAX_RATE_HZ:g} Hz; got {value})"
        )
    return rate


def _non_negative_duration(value: str) -> float:
    """argparse type for --duration: seconds to stream, not negative or nan."""
    try:
        duration = float(value)
    except ValueError:
        # let argparse report what a valid value is instead of leaking this
        # function's name ("invalid _non_negative_duration value: 'abc'")
        raise argparse.ArgumentTypeError(
            f"must be a non-negative duration in seconds (got {value!r})"
        ) from None
    # nan fails every comparison and a negative window closes before it opens:
    # both would silently publish nothing. 0 stays valid, as does inf (stream
    # until interrupted, with the nap clamped by the streaming loop).
    if math.isnan(duration) or duration < 0.0:
        raise argparse.ArgumentTypeError(
            f"must be a non-negative duration in seconds (got {value})"
        )
    return duration


def parse_args() -> argparse.Namespace:
    """Collect the demo knobs."""
    doc = __doc__ or "pyrcllite typed pub/sub demo"
    parser = argparse.ArgumentParser(description=doc.splitlines()[0])
    parser.add_argument(
        "--duration",
        type=_non_negative_duration,
        default=6.0,
        help="seconds to stream before the latch demo",
    )
    parser.add_argument(
        "--rate",
        type=_positive_rate,
        default=2.0,
        help=f"publish rate [Hz] (at most {_MAX_RATE_HZ:g} Hz)",
    )
    parser.add_argument("--topic", default="/py_pubsub", help="ROS topic")
    # "only publish" and "only subscribe" contradict each other: together they
    # would skip both nodes and the demo would silently do nothing and exit 0.
    # Let argparse reject the pair as a usage error (exit 2) before anything runs.
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pub-only", action="store_true", help="only publish")
    mode.add_argument("--sub-only", action="store_true", help="only subscribe")
    parser.add_argument("--port", type=int, help="own TCP port (init_dds topology)")
    parser.add_argument(
        "--peer",
        action="append",
        default=[],
        help="peer host:port to dial (repeatable)",
    )
    parser.add_argument("--domain", type=int, help="ROS domain id override")
    return parser.parse_args()


def main() -> None:
    """Stream Strings between two in-process nodes, then demo the latch."""
    args = parse_args()
    if args.port:
        pyrcllite.init_dds(args.port, args.peer, args.domain)

    listener = None if args.pub_only else pyrcllite.Node("py_listener")
    heard: list[str] = []
    late: list[str] = []  # filled by the latch demo below

    def on_string(msg: pyrcllite.String) -> None:
        heard.append(msg.data)
        print(f"heard: [{msg.data}]")

    def on_latched(msg: pyrcllite.String) -> None:
        late.append(msg.data)

    subscriptions = []
    spin_stop = threading.Event()
    spinner: threading.Thread | None = None
    if listener:
        subscriptions.append(
            listener.create_subscription(pyrcllite.String, args.topic, on_string)
        )

        def spin() -> None:
            while not spin_stop.is_set():
                assert listener is not None
                listener.spin_once(100)

        spinner = threading.Thread(target=spin, daemon=True)
        spinner.start()

    talker = None if args.sub_only else pyrcllite.Node("py_talker")
    pub = talker.create_publisher(pyrcllite.String, args.topic) if talker else None
    count = 0
    deadline = time.monotonic() + args.duration
    try:
        while time.monotonic() < deadline:
            if pub is not None:
                msg = pyrcllite.String(data=f"hello from pyrcllite #{count}")
                pub.publish(msg)
                print(f"published: [{msg.data}]")
                count += 1
            # --sub-only writes nothing: it just waits out the window while
            # the listener's spinner thread keeps dispatching callbacks.
            # Nap no longer than the window has left: a slow rate would
            # otherwise hold the demo a whole period past --duration (10 s at
            # 0.1 Hz), and a tiny rate would hand time.sleep() a value it
            # cannot express (1e300 s at 1e-300 Hz is an OverflowError).
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                time.sleep(min(1.0 / args.rate, remaining))
            except OverflowError:
                # --duration is itself out of range for time.sleep() (inf, or
                # more seconds than the platform can express): the window can
                # never be waited out, so stop streaming instead of crashing.
                break
    except KeyboardInterrupt:
        pass

    if not args.pub_only and not args.sub_only and listener and talker:
        # Transient-local latch: publish after the volatile phase, then let a
        # late-joining subscription receive it (map-path hot reload pattern).
        latched = pyrcllite.String(data=f"latched at #{count}")
        latch_pub = talker.create_publisher(
            pyrcllite.String, args.topic + "_latched", pyrcllite.QoS.latched()
        )
        latch_pub.publish(latched)
        subscriptions.append(
            listener.create_subscription(
                pyrcllite.String,
                args.topic + "_latched",
                on_latched,
                pyrcllite.QoS.latched(),
            )
        )
        time.sleep(1.0)
        print(
            f"latch demo: late joiner received {late}"
            + (" (OK)" if late == [latched.data] else " (FAILED)")
        )

    if talker is not None:
        talker.destroy()
    spin_stop.set()
    if spinner is not None:
        spinner.join()
    if listener:
        listener.destroy()
    print(f"done: published {count}, heard {len(heard)}")


if __name__ == "__main__":
    main()
