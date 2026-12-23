# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""Codec tests: golden wire bytes, round-trips and malformed-input handling.

The goldens pin the byte layout C++ rcllite / ROS 2 put on the wire (XCDR1
LE, alignment relative to the payload start after the 4-byte header).
"""

# Test names state the scenario.
# pylint: disable=missing-function-docstring

import struct
from dataclasses import fields, make_dataclass
from typing import cast

import pytest

from pyrcllite._cdr import CdrWriter, Message
from pyrcllite.messages import (
    WIRE_TYPES,
    CameraInfo,
    CompressedImage,
    Empty,
    Header,
    Image,
    MapMetaData,
    OccupancyGrid,
    Point,
    PointCloud2,
    PointField,
    Pose,
    PoseStamped,
    Quaternion,
    RegionOfInterest,
    String,
    Time,
    Transform,
    TransformStamped,
    Vector3,
)

_U32 = struct.Struct("<I").pack
_F64 = struct.Struct("<d").pack


def test_empty_golden():
    assert Empty().serialize() == b"\x00\x01\x00\x00"


def test_string_golden():
    # uint32 length (incl. NUL) + "Hi" + NUL
    assert String(data="Hi").serialize() == (b"\x00\x01\x00\x00" + _U32(3) + b"Hi\x00")


def test_pose_stamped_golden():
    # Time(sec=1, ns=2) + frame_id "world" pushes the payload offset to 18,
    # so the first float64 pads to 24 — the alignment case that matters.
    msg = PoseStamped(
        header=Header(stamp=Time(sec=1, nanosec=2), frame_id="world"),
        pose=Pose(position=Point(x=1.5), orientation=Quaternion(w=1.0)),
    )
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + struct.pack("<i", 1)  # sec
        + _U32(2)  # nanosec
        + _U32(6)  # "world\0"
        + b"world\x00"
        + b"\x00" * 6  # pad 18 -> 24 for the first float64
        + struct.pack("<7d", 1.5, 0, 0, 0, 0, 0, 1.0)  # position, quaternion
    )


def test_image_golden():
    msg = Image(
        header=Header(stamp=Time(sec=0, nanosec=0), frame_id=""),
        height=1,
        width=1,
        encoding="rgb8",
        is_bigendian=0,
        step=3,
        data=b"\x01\x02\x03",
    )
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + _U32(0)  # sec
        + _U32(0)  # nanosec
        + _U32(1)  # frame_id ""
        + b"\x00"
        + b"\x00" * 3  # pad 13 -> 16 for height
        + _U32(1)  # height
        + _U32(1)  # width
        + _U32(5)  # "rgb8\0"
        + b"rgb8\x00"
        + b"\x00"  # is_bigendian
        + b"\x00" * 2  # pad 34 -> 36 for step
        + _U32(3)  # step
        + _U32(3)  # data length
        + b"\x01\x02\x03"
    )


def test_camera_info_golden():
    msg = CameraInfo(height=320, width=240, distortion_model="", d=[1.5])
    zeros9 = struct.pack("<9d", *([0.0] * 9))
    zeros12 = struct.pack("<12d", *([0.0] * 12))
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + _U32(0)  # sec
        + _U32(0)  # nanosec
        + _U32(1)  # frame_id ""
        + b"\x00"
        + b"\x00" * 3  # pad 13 -> 16 for height
        + _U32(320)  # height
        + _U32(240)  # width
        + _U32(1)  # distortion_model ""
        + b"\x00"
        + b"\x00" * 3  # pad 29 -> 32 for the D length prefix
        + _U32(1)  # D length
        + b"\x00" * 4  # pad 36 -> 40 for the double element
        + _F64(1.5)
        + zeros9  # K (fixed, no prefix)
        + zeros9  # R
        + zeros12  # P
        + _U32(0)  # binning_x
        + _U32(0)  # binning_y
        + _U32(0) * 4  # roi x/y/height/width
        + b"\x00"  # roi do_rectify
    )


def test_compressed_image_golden():
    msg = CompressedImage(
        header=Header(stamp=Time(sec=1, nanosec=2), frame_id="cam"),
        format="h264",
        data=b"\x00\x00\x00\x01",
    )
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + struct.pack("<i", 1)  # sec
        + _U32(2)  # nanosec
        + _U32(4)  # frame_id "cam\0"
        + b"cam\x00"
        + _U32(5)  # format "h264\0"
        + b"h264\x00"
        + b"\x00" * 3  # pad 29 -> 32 for the data length prefix
        + _U32(4)  # data length
        + b"\x00\x00\x00\x01"
    )


def test_point_cloud2_golden():
    msg = PointCloud2(
        header=Header(frame_id=""),
        height=1,
        width=2,
        fields=[
            PointField(name="x", datatype=PointField.FLOAT32, count=1),
            PointField(name="rgb", offset=16, datatype=PointField.FLOAT32, count=1),
        ],
        is_bigendian=True,
        point_step=20,
        row_step=40,
        data=b"\x01\x02\x03\x04\x05\x06\x07",
        is_dense=True,
    )
    payload = msg.serialize()
    assert payload == (
        b"\x00\x01\x00\x00"
        + _U32(0)  # sec
        + _U32(0)  # nanosec
        + _U32(1)  # frame_id ""
        + b"\x00"
        + b"\x00" * 3  # pad 17 -> 20 for height
        + _U32(1)  # height
        + _U32(2)  # width
        + _U32(2)  # fields length
        + _U32(2)  # fields[0].name "x\0"
        + b"x\x00"
        + b"\x00" * 2  # pad 38 -> 40 for fields[0].offset
        + _U32(0)  # offset
        + b"\x07"  # datatype FLOAT32
        + b"\x00" * 3  # pad 45 -> 48 for fields[0].count
        + _U32(1)  # count
        + _U32(4)  # fields[1].name "rgb\0"
        + b"rgb\x00"
        + _U32(16)  # offset
        + b"\x07"  # datatype FLOAT32
        + b"\x00" * 3  # pad 65 -> 68 for fields[1].count
        + _U32(1)  # count
        + b"\x01"  # is_bigendian
        + b"\x00" * 3  # pad 73 -> 76 for point_step
        + _U32(20)  # point_step
        + _U32(40)  # row_step
        + _U32(7)  # data length
        + b"\x01\x02\x03\x04\x05\x06\x07"
        + b"\x01"  # is_dense
    )
    assert len(payload) == 96


def test_map_meta_data_golden():
    msg = MapMetaData(
        map_load_time=Time(sec=1, nanosec=2),
        resolution=0.05,
        width=4,
        height=2,
        origin=Pose(position=Point(x=1.0), orientation=Quaternion(w=1.0)),
    )
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + struct.pack("<i", 1)  # map_load_time.sec
        + _U32(2)  # map_load_time.nanosec
        + struct.pack("<f", 0.05)  # resolution
        + _U32(4)  # width
        + _U32(2)  # height
        + b"\x00" * 4  # pad 24 -> 28 for origin.position.x
        + struct.pack("<7d", 1.0, 0, 0, 0, 0, 0, 1.0)  # origin: position, quaternion
    )


def test_occupancy_grid_golden():
    msg = OccupancyGrid(
        header=Header(frame_id="ma"),
        info=MapMetaData(resolution=0.1, width=3, height=1),
        data=[0, 100, -1],
    )
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + _U32(0)  # sec
        + _U32(0)  # nanosec
        + _U32(3)  # frame_id "ma\0"
        + b"ma\x00"
        + b"\x00"  # pad 19 -> 20 for info.map_load_time.sec
        + _U32(0)  # map_load_time.sec
        + _U32(0)  # map_load_time.nanosec
        + struct.pack("<f", 0.1)  # resolution
        + _U32(3)  # width
        + _U32(1)  # height
        + b"\x00" * 4  # pad 40 -> 44 for info.origin.position.x
        + struct.pack("<7d", 0, 0, 0, 0, 0, 0, 1.0)  # origin
        + _U32(3)  # data length
        + b"\x00\x64\xff"  # free, occupied, unknown (int8, two's complement)
    )


def test_transform_stamped_golden():
    msg = TransformStamped(
        header=Header(frame_id="map"),
        child_frame_id="cam",
        transform=Transform(translation=Vector3(z=2.0)),
    )
    # header(frame_id "map") ends at offset 16; "cam\0" ends at 24, so the
    # float64s need no pad at all — the aligned-16 fast path.
    assert msg.serialize() == (
        b"\x00\x01\x00\x00"
        + _U32(0)  # sec
        + _U32(0)  # nanosec
        + _U32(4)  # frame_id "map\0"
        + b"map\x00"
        + _U32(4)  # child_frame_id "cam\0"
        + b"cam\x00"
        + struct.pack("<7d", 0, 0, 2.0, 0, 0, 0, 1.0)  # translation, rotation
    )


def test_roundtrips():
    pose = PoseStamped(
        header=Header(stamp=Time(sec=3, nanosec=7), frame_id="world"),
        pose=Pose(position=Point(x=1.0, y=2.0, z=3.0)),
    )
    image = Image(
        header=Header(frame_id="cam"),
        height=2,
        width=3,
        encoding="rgb8",
        step=9,
        data=bytes(range(18)),
    )
    camera = CameraInfo(
        height=1080,
        width=1920,
        distortion_model="rational_polynomial",
        d=[-0.1, 0.2],
        roi=RegionOfInterest(x_offset=1, do_rectify=True),
    )
    transform = TransformStamped(
        child_frame_id="base",
        transform=Transform(rotation=Quaternion(w=0.9), translation=Vector3(z=0.5)),
    )
    compressed = CompressedImage(
        header=Header(frame_id="cam"), format="jpeg", data=bytes(range(256))
    )
    cloud = PointCloud2(
        header=Header(stamp=Time(sec=4, nanosec=5), frame_id="lidar"),
        width=3,
        fields=[
            PointField(name="intensity", offset=12, datatype=PointField.FLOAT32),
            PointField(name="ring", offset=16, datatype=PointField.UINT16, count=2),
        ],
        point_step=20,
        row_step=60,
        data=bytes(180),
        is_dense=True,
    )
    grid = OccupancyGrid(
        header=Header(stamp=Time(sec=9, nanosec=8), frame_id="bev"),
        info=MapMetaData(
            # float32 on the wire: only exactly representable values echo back
            resolution=0.25,
            width=5,
            height=4,
            origin=Pose(position=Point(y=-0.5)),
        ),
        data=[-1, 0, 100] * 7,
    )
    for msg in (
        Empty(),
        OccupancyGrid(),
        String(data="hello"),
        pose,
        image,
        camera,
        transform,
        compressed,
        cloud,
        grid,
    ):
        assert type(msg).from_cdr(msg.serialize()) == msg, type(msg).__name__


def test_point_field_constants():
    # the .msg constants ride along as class attributes
    assert (PointField.INT8, PointField.UINT8) == (1, 2)
    assert (PointField.INT16, PointField.UINT16) == (3, 4)
    assert (PointField.INT32, PointField.UINT32) == (5, 6)
    assert (PointField.FLOAT32, PointField.FLOAT64) == (7, 8)
    assert [f.name for f in fields(PointField)] == [
        "name",
        "offset",
        "datatype",
        "count",
    ]


def test_wire_type_names():
    assert set(WIRE_TYPES) == {
        "builtin_interfaces/msg/Time",
        "std_msgs/msg/Empty",
        "std_msgs/msg/String",
        "std_msgs/msg/Header",
        "geometry_msgs/msg/Point",
        "geometry_msgs/msg/Pose",
        "geometry_msgs/msg/PoseStamped",
        "geometry_msgs/msg/Quaternion",
        "nav_msgs/msg/MapMetaData",
        "nav_msgs/msg/OccupancyGrid",
        "geometry_msgs/msg/TransformStamped",
        "sensor_msgs/msg/Image",
        "sensor_msgs/msg/CameraInfo",
        "sensor_msgs/msg/CompressedImage",
        "sensor_msgs/msg/PointCloud2",
        "sensor_msgs/msg/PointField",
    }
    for name, cls in WIRE_TYPES.items():
        assert cls.__type_name__ == name


def test_malformed_payloads_raise():
    good = String(data="ok").serialize()
    with pytest.raises(ValueError):
        String.from_cdr(b"\x00\x02\x00\x00")  # CDR-BE not supported
    with pytest.raises(ValueError):
        String.from_cdr(good[:6])  # truncated after the length prefix
    with pytest.raises(ValueError):
        String.from_cdr(b"")  # not even a header


# The wire walk is tested by shape, not by message: every primitive as a
# scalar, an unbounded and a fixed array, alone and at the first, middle and
# last position among neighbours of other alignments.
_ACCESSOR = {  # ROS primitive -> the CdrWriter accessor moving it
    "bool": "boolean",
    "byte": "uint8",
    "char": "uint8",
    "float32": "float32",
    "float64": "float64",
    "int8": "int8",
    "int16": "int16",
    "int32": "int32",
    "int64": "int64",
    "uint8": "uint8",
    "uint16": "uint16",
    "uint32": "uint32",
    "uint64": "uint64",
}
_SAMPLE = {
    "bool": True,
    "byte": 200,
    "char": 200,
    "float32": 1.5,
    "float64": -2.5,
    "int8": -7,
    "int16": -300,
    "int32": -70000,
    "int64": -7_000_000_000,
    "uint8": 200,
    "uint16": 60000,
    "uint32": 3_000_000_000,
    "uint64": 7_000_000_000,
}


def _declared(*wire: tuple[str, str]) -> type[Message]:
    """A throwaway message that declares exactly ``wire``."""
    cls = make_dataclass(
        "Declared",
        [(name, object, None) for name, _ in wire],
        bases=(Message,),
        namespace={"__wire__": wire},
    )
    return cast("type[Message]", cls)


def _scalar_bytes(wire, values) -> bytes:
    """The same fields through the scalar accessors alone."""
    writer = CdrWriter()
    for name, token in wire:
        ros_type, _, size = token.partition("[")
        items = [values[name]] if not size else list(values[name])
        if size == "]":
            writer.uint32(len(items))
        for item in items:
            if ros_type == "string":
                writer.string(item)
            else:
                getattr(writer, _ACCESSOR[ros_type])(item)
    return writer.payload()


@pytest.mark.parametrize("ros_type", [*_ACCESSOR, "string"])
def test_wire_walk_covers_every_shape(ros_type):
    is_string = ros_type == "string"
    sample: object = "s" if is_string else _SAMPLE[ros_type]
    blob = ros_type in ("byte", "char", "uint8")  # their [] fields are bytes
    neighbours = (("a", "uint8", 1), ("b", "string", "q"))
    shapes: list[tuple[str, object]] = [
        (ros_type, sample),
        (f"{ros_type}[]", b"" if blob else []),
        (f"{ros_type}[]", bytes([_SAMPLE[ros_type]] * 3) if blob else [sample] * 3),
        (f"{ros_type}[2]", [sample] * 2),
    ]
    for token, value in shapes:
        probed = ("x", token, value)
        layouts = (
            (probed,),
            (probed, *neighbours),
            (neighbours[0], probed, neighbours[1]),
            (*neighbours, probed),
        )
        for fields_ in layouts:
            declared = _declared(*[(n, t) for n, t, _ in fields_])
            values = {n: v for n, _, v in fields_}
            msg = declared(**values)
            payload = msg.serialize()
            assert payload == _scalar_bytes([(n, t) for n, t, _ in fields_], values)
            assert declared.from_cdr(payload) == msg


def test_wire_walk_rejects_a_wrong_sized_fixed_array():
    declared = _declared(("cov", "float64[9]"))
    with pytest.raises(ValueError, match=r"float64\[9\]: 3 elements"):
        declared(**{"cov": [0.0] * 3}).serialize()
