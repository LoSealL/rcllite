# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""The CDR engine under pyrcllite's message codecs.

Wire rules mirroring rcllite's C++ serializer (``src/rcllite/cdr.hpp``)
byte for byte: XCDR1 little-endian, alignment relative to the byte after
the 4-byte encapsulation header, strings as uint32 length (incl. NUL) +
bytes + NUL, sequence length prefixes 4-aligned with elements at their
own natural alignment, fixed-size arrays without a length prefix.  Every
scalar accessor aligns itself, so sequences and arrays only loop over
element accessors (``CdrWriter.<prim>`` / ``CdrReader.<prim>``, the string
pair, or ``message`` for nested messages).
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Sequence
from typing import ClassVar, Literal, TypeVar, cast, overload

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

    def primitive_sequence(self, values: Sequence[int | float], code: str) -> None:
        """A numeric sequence in one struct pass; ``code`` is its struct format."""
        self._pad(4)
        self.uint32(len(values))
        if values:
            self._pad(struct.calcsize(code))
            self.buf += struct.pack(f"<{len(values)}{code}", *values)

    def message(self, value: Message) -> None:
        # the codec protocol is private to the message classes by design
        value._write(self)  # pylint: disable=protected-access

    def sequence[T](
        self, values: Sequence[T], write_elem: Callable[[CdrWriter, T], None]
    ) -> None:
        self._pad(4)
        self.uint32(len(values))
        for value in values:
            write_elem(self, value)

    def array[T](
        self, values: Sequence[T], write_elem: Callable[[CdrWriter, T], None]
    ) -> None:
        for value in values:
            write_elem(self, value)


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

    @overload
    def primitive_sequence(
        self, code: Literal["b", "B", "h", "H", "i", "I", "q", "Q"]
    ) -> list[int]: ...

    @overload
    def primitive_sequence(self, code: Literal["f", "d"]) -> list[float]: ...

    def primitive_sequence(self, code: str) -> list[int] | list[float]:
        """The numeric sequence written by ``CdrWriter.primitive_sequence``."""
        size = struct.calcsize(code)
        count = self.sequence_len()
        if not count:
            return []  # an empty sequence aligns nothing, so consumes no padding
        self._pad(size)
        return list(struct.unpack(f"<{count}{code}", self._take(count * size)))

    def array[T](self, count: int, read_elem: Callable[[CdrReader], T]) -> list[T]:
        return [read_elem(self) for _ in range(count)]

    def sequence_of[T](self, read_elem: Callable[[CdrReader], T]) -> list[T]:
        return self.array(self.sequence_len(), read_elem)

    def message[T: Message](self, msg_type: type[T]) -> T:
        # the codec protocol is private to the message classes by design
        return cast(T, msg_type._read(self))  # pylint: disable=protected-access

    def messages[T: Message](
        self, msg_type: type[T], count: int | None = None
    ) -> list[T]:
        # a count means a fixed array, which carries no length prefix
        if count is None:
            count = self.sequence_len()
        return self.array(count, lambda reader: reader.message(msg_type))


class Message:
    """Base of the topic-capable message types (those with ``__type_name__``)."""

    __type_name__: ClassVar[str] = ""

    def serialize(self) -> bytes:
        writer = CdrWriter()
        self._write(writer)
        return writer.payload()

    @classmethod
    def from_cdr(cls: type[_T], data: bytes) -> _T:
        reader = CdrReader(data)
        return cast(_T, cls._read(reader))  # each subclass returns its own

    def _write(self, writer: CdrWriter) -> None:
        raise NotImplementedError

    @classmethod
    def _read(cls, reader: CdrReader) -> Message:
        raise NotImplementedError
