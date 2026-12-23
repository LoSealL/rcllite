# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""Typed CDR codecs for the ROS 2 message types shipped with pyrcllite.

The FFI layer is type-agnostic (raw CDR bytes + ROS type name); decoding and
encoding live here over the engine in ``_cdr.py``.  ``_types.py`` holds the
types ``tools/msg_codegen.py`` generates from the same pinned ``.msg``
files as the C++ ``rcllite_types`` headers (``bazelisk run
//tests:py_types_update`` regenerates it); the dataclasses below predate
that generator and are hand-written to the same wire rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ._cdr import CdrReader, CdrWriter, Message
from ._types import (
    GENERATED_TYPES,
    CompressedImage,
    Header,
    PointCloud2,
    PointField,
    Time,
)

__all__ = [
    "WIRE_TYPES",
    "CameraInfo",
    "CompressedImage",
    "Empty",
    "Header",
    "Image",
    "Message",
    "Point",
    "PointCloud2",
    "PointField",
    "Pose",
    "PoseStamped",
    "Quaternion",
    "RegionOfInterest",
    "String",
    "Time",
    "Transform",
    "TransformStamped",
    "Vector3",
]

# The per-message _write/_read pairs are direct translations of the wire
# rules in _cdr.py's module docstring; method names and inline comments
# carry the field they move.  The structs nest by calling each other's
# _write/_read.
# pylint: disable=missing-function-docstring,missing-class-docstring,protected-access


# --- std_msgs ----------------------------------------------------------------


@dataclass
class Empty(Message):
    """std_msgs/Empty — zero fields, only the encapsulation header on the wire."""

    __type_name__ = "std_msgs/msg/Empty"

    def _write(self, writer: CdrWriter) -> None:
        pass

    @classmethod
    def _read(cls, reader: CdrReader) -> Empty:
        return cls()


@dataclass
class String(Message):
    """std_msgs/String — a single ``data`` string."""

    __type_name__ = "std_msgs/msg/String"

    data: str = ""

    def _write(self, writer: CdrWriter) -> None:
        writer.string(self.data)

    @classmethod
    def _read(cls, reader: CdrReader) -> String:
        return cls(data=reader.string())


# --- geometry_msgs -----------------------------------------------------------


@dataclass
class Point:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0

    def _write(self, writer: CdrWriter) -> None:
        for v in (self.x, self.y, self.z):
            writer.float64(v)

    @classmethod
    def _read(cls, reader: CdrReader) -> Point:
        return cls(x=reader.float64(), y=reader.float64(), z=reader.float64())


@dataclass
class Vector3:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0

    def _write(self, writer: CdrWriter) -> None:
        for v in (self.x, self.y, self.z):
            writer.float64(v)

    @classmethod
    def _read(cls, reader: CdrReader) -> Vector3:
        return cls(x=reader.float64(), y=reader.float64(), z=reader.float64())


@dataclass
class Quaternion:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    w: float = 1.0

    def _write(self, writer: CdrWriter) -> None:
        for v in (self.x, self.y, self.z, self.w):
            writer.float64(v)

    @classmethod
    def _read(cls, reader: CdrReader) -> Quaternion:
        return cls(
            x=reader.float64(),
            y=reader.float64(),
            z=reader.float64(),
            w=reader.float64(),
        )


@dataclass
class Pose:
    position: Point = field(default_factory=Point)
    orientation: Quaternion = field(default_factory=Quaternion)

    def _write(self, writer: CdrWriter) -> None:
        self.position._write(writer)
        self.orientation._write(writer)

    @classmethod
    def _read(cls, reader: CdrReader) -> Pose:
        return cls(position=Point._read(reader), orientation=Quaternion._read(reader))


@dataclass
class PoseStamped(Message):
    """geometry_msgs/PoseStamped — header + pose (c2w in the repo convention)."""

    __type_name__ = "geometry_msgs/msg/PoseStamped"

    header: Header = field(default_factory=Header)
    pose: Pose = field(default_factory=Pose)

    def _write(self, writer: CdrWriter) -> None:
        self.header._write(writer)
        self.pose._write(writer)

    @classmethod
    def _read(cls, reader: CdrReader) -> PoseStamped:
        return cls(header=Header._read(reader), pose=Pose._read(reader))


@dataclass
class Transform:
    translation: Vector3 = field(default_factory=Vector3)
    rotation: Quaternion = field(default_factory=Quaternion)

    def _write(self, writer: CdrWriter) -> None:
        self.translation._write(writer)
        self.rotation._write(writer)

    @classmethod
    def _read(cls, reader: CdrReader) -> Transform:
        return cls(translation=Vector3._read(reader), rotation=Quaternion._read(reader))


@dataclass
class TransformStamped(Message):
    """geometry_msgs/TransformStamped — header + child_frame_id + transform."""

    __type_name__ = "geometry_msgs/msg/TransformStamped"

    header: Header = field(default_factory=Header)
    child_frame_id: str = ""
    transform: Transform = field(default_factory=Transform)

    def _write(self, writer: CdrWriter) -> None:
        self.header._write(writer)
        writer.string(self.child_frame_id)
        self.transform._write(writer)

    @classmethod
    def _read(cls, reader: CdrReader) -> TransformStamped:
        return cls(
            header=Header._read(reader),
            child_frame_id=reader.string(),
            transform=Transform._read(reader),
        )


# --- sensor_msgs -------------------------------------------------------------


@dataclass
class Image(Message):
    """sensor_msgs/Image — header + raster (rgb8 streams ride ``data``)."""

    __type_name__ = "sensor_msgs/msg/Image"

    header: Header = field(default_factory=Header)
    height: int = 0
    width: int = 0
    encoding: str = ""
    is_bigendian: int = 0
    step: int = 0
    data: bytes = b""

    def _write(self, writer: CdrWriter) -> None:
        self.header._write(writer)
        writer.uint32(self.height)
        writer.uint32(self.width)
        writer.string(self.encoding)
        writer.uint8(self.is_bigendian)
        writer.uint32(self.step)
        writer.byte_sequence(self.data)

    @classmethod
    def _read(cls, reader: CdrReader) -> Image:
        return cls(
            header=Header._read(reader),
            height=reader.uint32(),
            width=reader.uint32(),
            encoding=reader.string(),
            is_bigendian=reader.uint8(),
            step=reader.uint32(),
            data=reader.byte_sequence(),
        )


@dataclass
class RegionOfInterest:
    x_offset: int = 0
    y_offset: int = 0
    height: int = 0
    width: int = 0
    do_rectify: bool = False

    def _write(self, writer: CdrWriter) -> None:
        writer.uint32(self.x_offset)
        writer.uint32(self.y_offset)
        writer.uint32(self.height)
        writer.uint32(self.width)
        writer.boolean(self.do_rectify)

    @classmethod
    def _read(cls, reader: CdrReader) -> RegionOfInterest:
        return cls(
            x_offset=reader.uint32(),
            y_offset=reader.uint32(),
            height=reader.uint32(),
            width=reader.uint32(),
            do_rectify=reader.boolean(),
        )


@dataclass
class CameraInfo(Message):
    """sensor_msgs/CameraInfo — intrinsics latch (K/R/P rows concatenated)."""

    __type_name__ = "sensor_msgs/msg/CameraInfo"

    header: Header = field(default_factory=Header)
    height: int = 0
    width: int = 0
    distortion_model: str = ""
    d: list[float] = field(default_factory=list)
    k: list[float] = field(default_factory=lambda: [0.0] * 9)
    r: list[float] = field(default_factory=lambda: [0.0] * 9)
    p: list[float] = field(default_factory=lambda: [0.0] * 12)
    binning_x: int = 0
    binning_y: int = 0
    roi: RegionOfInterest = field(default_factory=RegionOfInterest)

    def _write(self, writer: CdrWriter) -> None:
        self.header._write(writer)
        writer.uint32(self.height)
        writer.uint32(self.width)
        writer.string(self.distortion_model)
        writer.double_sequence(self.d)
        writer.doubles(self.k)
        writer.doubles(self.r)
        writer.doubles(self.p)
        writer.uint32(self.binning_x)
        writer.uint32(self.binning_y)
        self.roi._write(writer)

    @classmethod
    def _read(cls, reader: CdrReader) -> CameraInfo:
        return cls(
            header=Header._read(reader),
            height=reader.uint32(),
            width=reader.uint32(),
            distortion_model=reader.string(),
            d=reader.double_sequence(),
            k=reader.doubles(9),
            r=reader.doubles(9),
            p=reader.doubles(12),
            binning_x=reader.uint32(),
            binning_y=reader.uint32(),
            roi=RegionOfInterest._read(reader),
        )


WIRE_TYPES: dict[str, type[Message]] = {
    cls.__type_name__: cls
    for cls in (
        *GENERATED_TYPES,
        Empty,
        String,
        PoseStamped,
        TransformStamped,
        Image,
        CameraInfo,
    )
}
"""Topic-capable codecs by ROS type name (``create_*`` validates against it)."""
