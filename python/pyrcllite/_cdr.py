# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""The CDR engine under pyrcllite's message codecs.

Wire rules mirroring rcllite's C++ serializer (``src/rcllite/cdr.hpp``)
byte for byte: XCDR1 little-endian, alignment relative to the byte after
the 4-byte encapsulation header, strings as uint32 length (incl. NUL) +
bytes + NUL, sequence length prefixes 4-aligned with elements at their
own natural alignment (an empty sequence aligns nothing), fixed-size
arrays without a length prefix.

A ``Message`` lists its fields in ``__wire__`` as ``(name, ROS type)``
pairs taken verbatim from its ``.msg``; ``_put``/``_get`` are the one
place that turns such a field into bytes.  The scalar accessors stay
for the hand-written codecs in ``messages.py``.
"""

from __future__ import annotations

import re
import struct
from typing import Any, ClassVar, Literal, TypeVar

_T = TypeVar("_T", bound="Message")

# One accessor per wire primitive; each carries the field it moves.
# pylint: disable=missing-function-docstring,missing-class-docstring
_CDR_LE_HEADER = b"\x00\x01\x00\x00"


class CdrWriter:
    """Builds a CDR-LE payload (encapsulation header included)."""

    __slots__ = ("buf",)

    def __init__(self) -> None:
        self.buf = bytearray(_CDR_LE_HEADER)

    def payload(self) -> bytes:
        return bytes(self.buf)

    def _pad(self, alignment: int) -> None:
        self.buf += b"\x00" * (-(len(self.buf) - 4) % alignment)

    def boolean(self, value: bool) -> None:
        self.buf += b"\x01" if value else b"\x00"

    def uint8(self, value: int) -> None:
        self.buf += struct.pack("<B", value)

    def int8(self, value: int) -> None:
        self.buf += struct.pack("<b", value)

    def int16(self, value: int) -> None:
        self._pad(2)
        self.buf += struct.pack("<h", value)

    def uint16(self, value: int) -> None:
        self._pad(2)
        self.buf += struct.pack("<H", value)

    def int32(self, value: int) -> None:
        self._pad(4)
        self.buf += struct.pack("<i", value)

    def uint32(self, value: int) -> None:
        self._pad(4)
        self.buf += struct.pack("<I", value)

    def int64(self, value: int) -> None:
        self._pad(8)
        self.buf += struct.pack("<q", value)

    def uint64(self, value: int) -> None:
        self._pad(8)
        self.buf += struct.pack("<Q", value)

    def float32(self, value: float) -> None:
        self._pad(4)
        self.buf += struct.pack("<f", value)

    def float64(self, value: float) -> None:
        self._pad(8)
        self.buf += struct.pack("<d", value)

    def string(self, value: str) -> None:
        raw = value.encode("utf-8")
        self.uint32(len(raw) + 1)
        self.buf += raw + b"\x00"

    def byte_sequence(self, value: bytes) -> None:
        self._pad(4)
        self.uint32(len(value))
        self.buf += value

    def double_sequence(self, values: list[float]) -> None:
        self._pad(4)
        self.uint32(len(values))
        if values:
            self._pad(8)
            self.buf += struct.pack(f"<{len(values)}d", *values)

    def doubles(self, values: list[float]) -> None:
        if values:
            self._pad(8)
            self.buf += struct.pack(f"<{len(values)}d", *values)


class CdrReader:
    """Parses a CDR-LE payload (encapsulation header included)."""

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes) -> None:
        if len(data) < 4 or data[0] != 0 or data[1] != 1:
            raise ValueError(
                "not a CDR-LE buffer (expected 00 01 encapsulation header)"
            )
        self.data = data
        self.pos = 4

    def _pad(self, alignment: int) -> None:
        self.pos += -(self.pos - 4) % alignment
        if self.pos > len(self.data):
            raise ValueError("CDR alignment runs past end of buffer")

    def _take(self, size: int) -> bytes:
        if self.pos + size > len(self.data):
            raise ValueError("CDR read past end of buffer")
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def boolean(self) -> bool:
        return self._take(1) != b"\x00"

    def uint8(self) -> int:
        return self._take(1)[0]

    def int8(self) -> int:
        return struct.unpack("<b", self._take(1))[0]

    def int16(self) -> int:
        self._pad(2)
        return struct.unpack("<h", self._take(2))[0]

    def uint16(self) -> int:
        self._pad(2)
        return struct.unpack("<H", self._take(2))[0]

    def int32(self) -> int:
        self._pad(4)
        return struct.unpack("<i", self._take(4))[0]

    def uint32(self) -> int:
        self._pad(4)
        return struct.unpack("<I", self._take(4))[0]

    def int64(self) -> int:
        self._pad(8)
        return struct.unpack("<q", self._take(8))[0]

    def uint64(self) -> int:
        self._pad(8)
        return struct.unpack("<Q", self._take(8))[0]

    def float32(self) -> float:
        self._pad(4)
        return struct.unpack("<f", self._take(4))[0]

    def float64(self) -> float:
        self._pad(8)
        return struct.unpack("<d", self._take(8))[0]

    def string(self) -> str:
        length = self.uint32()
        if length == 0:
            raise ValueError("invalid string length 0 in CDR stream")
        return self._take(length)[:-1].decode("utf-8")

    def byte_sequence(self) -> bytes:
        self._pad(4)
        length = self.uint32()
        return self._take(length)

    def double_sequence(self) -> list[float]:
        count = self.sequence_len()
        if not count:
            return []
        self._pad(8)
        return list(struct.unpack(f"<{count}d", self._take(count * 8)))

    def doubles(self, count: int) -> list[float]:
        self._pad(8)
        return list(struct.unpack(f"<{count}d", self._take(count * 8)))

    def sequence_len(self) -> int:
        self._pad(4)
        return self.uint32()


# ROS primitive -> (struct format, size): the one table of wire primitives.
_PRIM: dict[str, tuple[str, int]] = {
    "bool": ("?", 1),
    "byte": ("B", 1),
    "char": ("B", 1),
    "float32": ("f", 4),
    "float64": ("d", 8),
    "int8": ("b", 1),
    "int16": ("h", 2),
    "int32": ("i", 4),
    "int64": ("q", 8),
    "uint8": ("B", 1),
    "uint16": ("H", 2),
    "uint32": ("I", 4),
    "uint64": ("Q", 8),
}
_BYTES = ("uint8", "byte", "char")  # their sequences are `bytes` in Python
_TOKEN = re.compile(r"^([^\[\]]+)(?:\[(\d*)\])?$")
_BY_TYPE_NAME: dict[str, type[Message]] = {}  # nested types by "pkg/msg/Name"
_PLANS: dict[type[Message], tuple[_Field, ...]] = {}

# The codec protocol (_write/_read) is private to the message classes by
# design; the walk below is its one generic implementation.
# pylint: disable=protected-access


type _Kind = Literal["scalar", "seq", "array"]
type _Field = tuple[str, _Kind, str, int, type[Message] | None]
# (field name, kind, ROS type, fixed length or 0, nested message class)


def _shape(token: str) -> tuple[str, _Kind, int]:
    """(ROS type, kind, fixed length or 0) of one ``__wire__`` type."""
    m = _TOKEN.match(token)
    if not m:
        raise ValueError(f"not a ROS type: {token!r}")
    ros_type, count = m.groups()
    if count is None:
        return ros_type, "scalar", 0
    return ros_type, "seq" if not count else "array", int(count or 0)


def _plan(cls: type[Message]) -> tuple[_Field, ...]:
    """The parsed ``__wire__`` of ``cls``, nested types resolved."""
    plan = _PLANS.get(cls)
    if plan is None:
        wire = getattr(cls, "__wire__", None)
        if wire is None:
            raise NotImplementedError(f"{cls.__name__} declares no __wire__")
        rows = []
        for name, token in wire:
            ros_type, kind, n = _shape(token)
            nested = None
            if ros_type not in _PRIM and ros_type != "string":
                key = ros_type.replace("/", "/msg/")
                if key not in _BY_TYPE_NAME:
                    raise TypeError(f"{cls.__name__}.{name}: {ros_type} is no Message")
                nested = _BY_TYPE_NAME[key]
            rows.append((name, kind, ros_type, n, nested))
        plan = _PLANS[cls] = tuple(rows)
    return plan


def _put(w: CdrWriter, f: _Field, value: Any) -> None:
    """Write one field value; ``f`` says how it sits on the wire."""
    _, kind, ros_type, n, nested = f
    if kind == "seq":
        if ros_type in _BYTES:
            w.byte_sequence(value)
            return
        w.uint32(len(value))  # the length prefix aligns itself to 4
    elif kind == "array":
        if len(value) != n:  # no length prefix on the wire to disagree with
            raise ValueError(f"{ros_type}[{n}]: {len(value)} elements")
    else:
        value = (value,)
    if nested is not None:
        for m in value:
            m._write(w)
    elif ros_type == "string":
        for s in value:
            w.string(s)
    elif value:  # an empty sequence aligns nothing
        code, size = _PRIM[ros_type]
        w._pad(size)
        w.buf += struct.pack(f"<{len(value)}{code}", *value)


def _get(r: CdrReader, f: _Field) -> Any:
    """Read one field value; ``f`` says how it sits on the wire."""
    _, kind, ros_type, n, nested = f
    if kind == "seq":
        if ros_type in _BYTES:
            return r.byte_sequence()
        count = r.sequence_len()
    else:
        count = n or 1
    if nested is not None:
        values = [nested._read(r) for _ in range(count)]
    elif ros_type == "string":
        values = [r.string() for _ in range(count)]
    elif not count:  # an empty sequence aligns nothing
        return []
    else:
        code, size = _PRIM[ros_type]
        r._pad(size)
        values = list(struct.unpack(f"<{count}{code}", r._take(count * size)))
    return values[0] if kind == "scalar" else values


class Message:
    """Base of the topic-capable message types (those with ``__type_name__``)."""

    __type_name__: ClassVar[str] = ""

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if cls.__type_name__:
            _BY_TYPE_NAME[cls.__type_name__] = cls

    def serialize(self) -> bytes:
        writer = CdrWriter()
        self._write(writer)
        return writer.payload()

    @classmethod
    def from_cdr(cls: type[_T], data: bytes) -> _T:
        return cls._read(CdrReader(data))

    def _write(self, writer: CdrWriter) -> None:
        for f in _plan(type(self)):
            _put(writer, f, getattr(self, f[0]))

    @classmethod
    def _read(cls: type[_T], reader: CdrReader) -> _T:
        return cls(**{f[0]: _get(reader, f) for f in _plan(cls)})
