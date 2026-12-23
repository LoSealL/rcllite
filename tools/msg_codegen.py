#!/usr/bin/env python3
# Copyright 2026 rcllite contributors
# Licensed under the Apache License, Version 2.0
"""rcllite message/service code generator.

Converts ROS 2 .msg and .srv definition files into self-contained C++17
headers with:
  * plain structs mirroring the ROS 2 message layout
  * rcl::MessageType<T> specializations carrying the DDS type name
    ("pkg::msg::dds_::Name_" / "pkg::srv::dds_::Name_Request_") and CDR
    serialize/deserialize code byte-compatible with ROS 2 (XCDR1/CDR-LE)

and, with --py-out, the pyrcllite codecs (python/pyrcllite/_types.py) for
the same .msg files: dataclasses over the CdrWriter/CdrReader of
pyrcllite/_cdr.py, emitted from the same parsed definitions so both
languages share one wire layout.

Wire rules (verified against rmw_cyclonedds captures):
  * sequence length prefixes are uint32 and always 4-aligned
  * elements keep their own alignment after the length

Usage:
  msg_codegen.py --package rcl_interfaces --output types --files A.msg B.srv
  msg_codegen.py --py-out python/pyrcllite/_types.py --files <pkg>/msg/X.msg
"""

import argparse
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# ros primitive -> (write/read method suffix, wire alignment)
PRIM = {
    "bool": ("bool", 1),
    "byte": ("byte", 1),
    "char": ("char", 1),
    "float32": ("float32", 4),
    "float64": ("float64", 8),
    "int8": ("int8", 1),
    "int16": ("int16", 2),
    "int32": ("int32", 4),
    "int64": ("int64", 8),
    "uint8": ("uint8", 1),
    "uint16": ("uint16", 2),
    "uint32": ("uint32", 4),
    "uint64": ("uint64", 8),
}

CPP_PRIM = {
    "bool": "bool",
    "byte": "uint8_t",
    "char": "uint8_t",
    "float32": "float",
    "float64": "double",
    "int8": "int8_t",
    "int16": "int16_t",
    "int32": "int32_t",
    "int64": "int64_t",
    "uint8": "uint8_t",
    "uint16": "uint16_t",
    "uint32": "uint32_t",
    "uint64": "uint64_t",
}


def split_pkg_type(token: str) -> tuple[str, str]:
    pkg, _, name = token.partition("/")
    if not pkg or not name:
        raise ValueError(f"nested type must be pkg/Name, got: {token}")
    return pkg, name


def snake_to_camel(s: str) -> str:
    # preserve already-camelCase identifiers (capitalize() would lowercase them)
    return "".join(p[:1].upper() + p[1:] for p in s.split("_"))


def camel_to_snake(s: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", s).lower()


@dataclass
class Member:
    ros_type: str  # primitive | "string" | "pkg/Name" (nested)
    name: str = ""
    is_seq: bool = False  # T[] or T[<=N]
    fixed_len: int | None = None  # T[N]
    default: str = ""


@dataclass
class Constant:
    ros_type: str  # primitive | "string"
    name: str = ""
    value: str = ""  # literal as written


@dataclass
class MsgDef:
    package: str
    name: str  # CamelCase
    members: list[Member] = field(default_factory=list)
    constants: list[Constant] = field(default_factory=list)


@dataclass
class SrvDef:
    package: str
    name: str
    request: MsgDef
    response: MsgDef


def parse_msg(text: str, package: str, name: str) -> MsgDef:
    msg = MsgDef(package=package, name=name)
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        # constants ("uint8 PARAMETER_BOOL=1") carry no data; the C++ side
        # skips them, the Python side emits them as class attributes
        const = re.match(
            r"^([A-Za-z_][A-Za-z0-9_]*)\s+([A-Z_][A-Z0-9_]*)\s*=\s*(.*)$", line
        )
        if const:
            msg.constants.append(Constant(const[1], const[2], const[3].strip()))
            continue
        m = re.match(
            r"^([A-Za-z_][A-Za-z0-9_/]*(?:<=\d+)?)(\[[^\]]*\])?\s+"
            r"([a-z][A-Za-z0-9_]*)(?:\s+(.*))?$",
            line,
        )
        if not m:
            raise ValueError(f"{package}/{name}: cannot parse line: {line!r}")
        type_tok, bracket, member_name, rest = (
            m.group(1),
            m.group(2),
            m.group(3),
            m.group(4),
        )
        member = Member(ros_type=type_tok, name=member_name)
        if type_tok == "wstring":
            raise ValueError(f"{package}/{name}: wstring is not supported")
        if type_tok.startswith("string<="):
            type_tok = "string"  # bounded strings serialize like strings
            member.ros_type = "string"
        if bracket is not None:
            inner = bracket[1:-1]
            if inner == "":
                member.is_seq = True
            elif inner.startswith("<="):
                member.is_seq = True  # bounded sequence == sequence on the wire
            else:
                member.fixed_len = int(inner)
        if rest:
            member.default = rest.strip()
        # same-package nested types may omit the package prefix (e.g.
        # ByteMultiArray.msg refers to "MultiArrayLayout layout")
        if (
            member.ros_type not in PRIM
            and member.ros_type != "string"
            and "/" not in member.ros_type
        ):
            member.ros_type = f"{package}/{member.ros_type}"
        msg.members.append(member)
    return msg


def parse_srv(text: str, package: str, name: str) -> SrvDef:
    req_s, sep, resp_s = text.partition("---")
    if not sep:
        raise ValueError(f"service {name} lacks '---' separator")
    return SrvDef(
        package=package,
        name=name,
        request=parse_msg(req_s, package, name + "_Request"),
        response=parse_msg(resp_s, package, name + "_Reply"),
    )


# ---------------------------------------------------------------------------
# C++ emission


def cpp_type(member: Member) -> str:
    t = member.ros_type
    if t in PRIM:
        base = CPP_PRIM[t]
    elif t == "string":
        base = "std::string"
    else:
        pkg, nm = split_pkg_type(t)
        base = f"{pkg}::msg::{nm}"
    if member.is_seq:
        return f"std::vector<{base}>"
    if member.fixed_len is not None:
        return f"std::array<{base}, {member.fixed_len}>"
    return base


def default_init(member: Member) -> str:
    t = member.ros_type
    if member.is_seq or member.fixed_len is not None:
        return ""
    d = member.default
    if t == "bool" and d:
        return "true" if d == "true" else "false"
    if t == "string" and d:
        if d.startswith('"') and d.endswith('"'):
            return d
        return f'"{d}"'
    if t in PRIM and d:
        suffix = "u" if CPP_PRIM[t].startswith("u") else ""
        dot = ""
        return f"static_cast<{CPP_PRIM[t]}>({d}{suffix}{dot})"
    if t == "bool":
        return "false"
    if t in ("float32", "float64"):
        return "0.0"
    if t in PRIM:
        return f"static_cast<{CPP_PRIM[t]}>(0)"
    return ""


def emit_serialize(member: Member) -> str:
    t = member.ros_type
    f_ = f"msg.{member.name}"
    if member.is_seq:
        lines = [
            "w.align_to(4);",
            f"w.write_uint32(static_cast<uint32_t>({f_}.size()));",
        ]
        if t in PRIM:
            # Bulk path: one aligned memcpy for the whole sequence -- the
            # per-element writers' wire layout exactly, minus 2.7M-iteration
            # loops on image-sized byte arrays (~85 ms -> sub-ms).  bool
            # sequences keep the loop: std::vector<bool> is bit-packed and
            # has no contiguous data().
            if t == "bool":
                lines.append(
                    f"for (const auto & e : {f_}) {{ w.write_{PRIM[t][0]}(e); }}"
                )
            else:
                lines.append(
                    f"if (!{f_}.empty()) {{"
                    f" w.write_aligned({f_}.data(),"
                    f" {f_}.size() * sizeof({CPP_PRIM[t]}), sizeof({CPP_PRIM[t]})); }}"
                )
        elif t == "string":
            lines.append(f"for (const auto & e : {f_}) {{ w.write_string(e); }}")
        else:
            pkg, nm = split_pkg_type(t)
            lines.append(
                f"for (const auto & e : {f_}) {{ {pkg}::msg::{nm}::serialize(e, w); }}"
            )
        return "\n    ".join(lines)
    if member.fixed_len is not None:
        if t in PRIM:
            align = PRIM[t][1]
            elem = CPP_PRIM[t]
            return (
                f"w.align_to({align});\n    "
                f"w.write_bytes({f_}.data(), {f_}.size() * sizeof({elem}));"
            )
        if t == "string":
            return f"for (const auto & e : {f_}) {{ w.write_string(e); }}"
        pkg, nm = split_pkg_type(t)
        return f"for (const auto & e : {f_}) {{ {pkg}::msg::{nm}::serialize(e, w); }}"
    # scalar
    if t in PRIM:
        return f"w.write_{PRIM[t][0]}({f_});"
    if t == "string":
        return f"w.write_string({f_});"
    pkg, nm = split_pkg_type(t)
    return f"{pkg}::msg::{nm}::serialize({f_}, w);"


def emit_deserialize(member: Member) -> str:
    t = member.ros_type
    f_ = f"msg.{member.name}"
    if member.is_seq:
        # own scope (several sequences may declare `n`); 4-aligned length;
        # the `n > remaining` guard rejects corrupt/hostile lengths before
        # the resize could allocate gigabytes (every element needs >= 1 byte)
        guard = "if (n > r.remaining()) { return false; }\n    "
        # resize(n) without a clear(): a message reused across samples keeps
        # its capacity (and, for nested sequences, the capacity of the
        # elements it still holds); every element is overwritten below.
        if t in PRIM:
            # Bulk read (the serialize side's mirror): one aligned memcpy.
            # bool keeps the loop (std::vector<bool> is bit-packed).
            if t == "bool":
                return (
                    f"{{\n    r.align_to(4);\n    "
                    f"const uint32_t n = r.read_uint32();\n    {guard}"
                    f"{f_}.resize(n);\n    "
                    f"for (uint32_t i = 0; i < n; ++i) {{ "
                    f"{f_}[i] = r.read_{PRIM[t][0]}(); }}\n  }}"
                )
            return (
                f"{{\n    r.align_to(4);\n    "
                f"const uint32_t n = r.read_uint32();\n    {guard}"
                f"{f_}.resize(n);\n    "
                f"if (n) {{ r.align_to({PRIM[t][1]});"
                f" r.read_bytes({f_}.data(), n * sizeof({CPP_PRIM[t]})); }}\n  }}"
            )
        if t == "string":
            return (
                f"{{\n    r.align_to(4);\n    "
                f"const uint32_t n = r.read_uint32();\n    {guard}"
                f"{f_}.clear(); {f_}.reserve(n);\n    "
                f"for (uint32_t i = 0; i < n; ++i) {{ "
                f"{f_}.push_back(r.read_string()); }}\n  }}"
            )
        pkg, nm = split_pkg_type(t)
        return (
            f"{{\n    r.align_to(4);\n    "
            f"const uint32_t n = r.read_uint32();\n    {guard}"
            f"{f_}.resize(n);\n    "
            f"for (auto & e : {f_}) {{ if (!{pkg}::msg::{nm}::deserialize(e, r)) "
            f"{{ return false; }} }}\n  }}"
        )
    if member.fixed_len is not None:
        if t in PRIM:
            return (
                f"r.align_to({PRIM[t][1]});\n    "
                f"r.read_bytes({f_}.data(), {f_}.size() * sizeof({CPP_PRIM[t]}));"
            )
        if t == "string":
            return f"for (auto & e : {f_}) {{ e = r.read_string(); }}"
        pkg, nm = split_pkg_type(t)
        return (
            f"for (auto & e : {f_}) {{ if (!{pkg}::msg::{nm}::deserialize(e, r)) "
            f"{{ return false; }} }}"
        )
    if t in PRIM:
        return f"{f_} = r.read_{PRIM[t][0]}();"
    if t == "string":
        return f"{f_} = r.read_string();"
    pkg, nm = split_pkg_type(t)
    return f"if (!{pkg}::msg::{nm}::deserialize({f_}, r)) {{ return false; }}"


def struct_body(msg: MsgDef, indent: str = "  ") -> str:
    lines = []
    for m in msg.members:
        init = default_init(m)
        init_txt = f" {{{init}}}" if init else ""
        lines.append(f"{indent}{cpp_type(m)} {m.name}{init_txt};")
    if not lines:
        lines.append(f"{indent}char _rcllite_empty_{{0}};  // empty message")
    return "\n".join(lines)


def serialize_method(msg: MsgDef, indent: str) -> str:
    body = "\n".join(f"{indent}  {emit_serialize(m)}" for m in msg.members)
    if not body:
        body = f"{indent}  (void)msg;"
    return (
        f"{indent}static void serialize(const M & msg, rcl::CdrWriter & w)\n"
        f"{indent}{{\n{body}\n{indent}}}"
    )


def deserialize_method(msg: MsgDef, indent: str) -> str:
    body = "\n".join(f"{indent}  {emit_deserialize(m)}" for m in msg.members)
    if not body:
        body = f"{indent}  (void)msg;"
    return (
        f"{indent}static bool deserialize(M & msg, rcl::CdrReader & r)\n"
        f"{indent}{{\n{body}\n{indent}  return true;\n{indent}}}"
    )


def includes_for(
    msgs: list[MsgDef], own_package: str, own_name: str | None = None
) -> str:
    deps = set()
    for msg in msgs:
        for m in msg.members:
            t = m.ros_type
            if t in PRIM or t == "string":
                continue
            pkg, nm = split_pkg_type(t)
            if pkg == own_package and nm == own_name:
                continue  # never include self
            deps.add(f'#include "rcllite_types/{pkg}/{camel_to_snake(nm)}.hpp"')
    return "\n".join(sorted(deps))


def emit_msg_header(msg: MsgDef) -> str:
    pkg, name = msg.package, msg.name
    guard = f"RCLLITE_TYPES__{pkg.upper()}__{camel_to_snake(name).upper()}__"
    inc = includes_for([msg], pkg, name)
    return f"""// Generated by rcllite tools/msg_codegen.py -- DO NOT EDIT
// Source: {pkg}/msg/{camel_to_snake(name)}.msg
#ifndef {guard}
#define {guard}

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "rcllite/cdr.hpp"
#include "rcllite/msg_traits.hpp"
{inc}

namespace {pkg}
{{
namespace msg
{{

struct {name}
{{
  using M = {name};

{struct_body(msg)}

{serialize_method(msg, "  ")}

{deserialize_method(msg, "  ")}
}};

}}  // namespace msg
}}  // namespace {pkg}

namespace rcl
{{

template<>
struct MessageType<{pkg}::msg::{name}>
{{
  static const char * dds_name()
  {{
    return "{pkg}::msg::dds_::{name}_";
  }}
}};

}}  // namespace rcl

#endif  // {guard}
"""


def emit_srv_header(srv: SrvDef) -> str:
    pkg, name = srv.package, srv.name
    guard = f"RCLLITE_TYPES__{pkg.upper()}__{camel_to_snake(name).upper()}__"
    inc = includes_for([srv.request, srv.response], pkg, name)

    def part(part_msg: MsgDef, cpp_name: str) -> str:
        return f"""  struct {cpp_name}
  {{
    using M = {cpp_name};

{struct_body(part_msg, "    ")}

{serialize_method(part_msg, "    ")}

{deserialize_method(part_msg, "    ")}
  }};"""

    return f"""// Generated by rcllite tools/msg_codegen.py -- DO NOT EDIT
// Source: {pkg}/srv/{camel_to_snake(name)}.srv
#ifndef {guard}
#define {guard}

#include <array>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

#include "rcllite/cdr.hpp"
#include "rcllite/msg_traits.hpp"
{inc}

namespace {pkg}
{{
namespace srv
{{

struct {name}
{{
{part(srv.request, "Request")}

{part(srv.response, "Response")}
}};

}}  // namespace srv
}}  // namespace {pkg}

namespace rcl
{{

template<>
struct MessageType<{pkg}::srv::{name}::Request>
{{
  static const char * dds_name() {{ return "{pkg}::srv::dds_::{name}_Request_"; }}
}};

template<>
struct MessageType<{pkg}::srv::{name}::Response>
{{
  // note: the DDS *type* suffix is _Response_ even though the reply *topic*
  // is named rr/<fqn>Reply — this mirrors the rosidl/rmw conventions
  static const char * dds_name() {{ return "{pkg}::srv::dds_::{name}_Response_"; }}
}};

}}  // namespace rcl

#endif  // {guard}
"""


# ---------------------------------------------------------------------------
# Python emission (pyrcllite codecs)

_PY_WIDTH = 88

_PY_MODULE_HEAD = '''# Generated by rcllite tools/msg_codegen.py -- DO NOT EDIT
"""ROS 2 message codecs generated from the pinned upstream definitions.

``bazelisk run //tests:py_types_update`` rewrites this file from the
sources below; ``bazelisk test //tests:py_types_up_to_date`` fails while
it differs from them.  The wire rules are those of ``_cdr.py``.

Sources:
'''


def _py_method(t: str) -> str:
    # the CdrWriter/CdrReader method moving primitive t
    return {"bool": "boolean", "byte": "uint8", "char": "uint8"}.get(t, t)


# struct format of each primitive: numeric sequences travel in one struct pass
_PY_STRUCT = {
    "byte": "B",
    "char": "B",
    "float32": "f",
    "float64": "d",
    "int8": "b",
    "int16": "h",
    "int32": "i",
    "int64": "q",
    "uint8": "B",
    "uint16": "H",
    "uint32": "I",
    "uint64": "Q",
}


def _py_scalar(t: str) -> str:
    if t == "string":
        return "str"
    if t in PRIM:
        if t == "bool":
            return "bool"
        return "float" if t in ("float32", "float64") else "int"
    return split_pkg_type(t)[1]


def _py_is_bytes(member: Member) -> bool:
    # uint8[] is the one sequence kept as an immutable buffer
    return member.is_seq and member.ros_type in ("uint8", "byte", "char")


def _py_element(member: Member) -> str:
    # the unbound CdrWriter method moving one element of a sequence or array
    if member.ros_type in PRIM:
        return f"CdrWriter.{_py_method(member.ros_type)}"
    if member.ros_type == "string":
        return "CdrWriter.string"
    return "CdrWriter.message"


def py_type(member: Member) -> str:
    """The Python field annotation mirroring cpp_type()."""
    if _py_is_bytes(member):
        return "bytes"
    scalar = _py_scalar(member.ros_type)
    if member.is_seq or member.fixed_len is not None:
        return f"list[{scalar}]"
    return scalar


def py_default(member: Member) -> str:
    """The dataclass field default mirroring default_init()."""
    if _py_is_bytes(member):
        return 'b""'
    if member.is_seq or member.fixed_len is not None:
        return "field(default_factory=list)"
    t, d = member.ros_type, member.default
    if d:
        if t == "bool":
            return "True" if d == "true" else "False"
        if t == "string":
            quoted = d.startswith('"') and d.endswith('"')
            return repr(d[1:-1] if quoted else d)
        if t in ("float32", "float64"):
            return repr(float(d))
        if t in PRIM:
            return str(int(d, 0))
    if t in ("float32", "float64"):
        return "0.0"
    if t == "string":
        return '""'
    if t in PRIM:
        return "False" if t == "bool" else "0"
    return f"field(default_factory={split_pkg_type(t)[1]})"


def py_const(constant: Constant) -> tuple[str, str]:
    """The (annotation, literal) of a .msg constant."""
    t, v = constant.ros_type, constant.value
    if t == "string":
        quoted = v.startswith('"') and v.endswith('"')
        return "str", repr(v[1:-1] if quoted else v)
    if t == "bool":
        return "bool", "True" if v == "true" else "False"
    if t in ("float32", "float64"):
        return "float", repr(float(v))
    if t in PRIM:
        return "int", str(int(v, 0))
    raise ValueError(f"unsupported constant type: {t}")


def _py_call(prefix: str, args: list[str], indent: str) -> list[str]:
    """Lay out ``prefix(args)`` as ruff format leaves it: one line, else one
    argument per line under the opening bracket with a trailing comma."""
    one_line = f"{indent}{prefix}{', '.join(args)})"
    if len(one_line) <= _PY_WIDTH:
        return [one_line]
    return [f"{indent}{prefix}"] + [f"{indent}    {a}," for a in args] + [f"{indent})"]


def py_write(member: Member, indent: str) -> list[str]:
    """The ``_write`` statement(s) for one field."""
    t, f_ = member.ros_type, f"self.{member.name}"
    if member.is_seq:
        if _py_is_bytes(member):
            return _py_call("writer.byte_sequence(", [f_], indent)
        if t == "float64":
            return _py_call("writer.double_sequence(", [f_], indent)
        if t in _PY_STRUCT:
            return _py_call(
                "writer.primitive_sequence(", [f_, f'"{_PY_STRUCT[t]}"'], indent
            )
        return _py_call("writer.sequence(", [f_, _py_element(member)], indent)
    if member.fixed_len is not None:
        if t == "float64":
            return _py_call("writer.doubles(", [f_], indent)
        return _py_call("writer.array(", [f_, _py_element(member)], indent)
    if t in PRIM or t == "string":
        return _py_call(f"writer.{_py_method(t)}(", [f_], indent)
    return _py_call(f"{f_}._write(", ["writer"], indent)


def py_read(member: Member) -> str:
    """The reader expression producing one field."""
    t = member.ros_type
    if member.is_seq:
        if _py_is_bytes(member):
            return "reader.byte_sequence()"
        if t == "float64":
            return "reader.double_sequence()"
        if t in _PY_STRUCT:
            return f'reader.primitive_sequence("{_PY_STRUCT[t]}")'
        if t == "string":
            return "reader.sequence_of(CdrReader.string)"
        return f"reader.messages({split_pkg_type(t)[1]})"
    if member.fixed_len is not None:
        n = str(member.fixed_len)
        if t == "float64":
            return f"reader.doubles({n})"
        if t in PRIM:
            return f"reader.array({n}, CdrReader.{_py_method(t)})"
        if t == "string":
            return f"reader.array({n}, CdrReader.string)"
        return f"reader.messages({split_pkg_type(t)[1]}, {n})"
    if t in PRIM:
        return f"reader.{_py_method(t)}()"
    if t == "string":
        return "reader.string()"
    return f"{split_pkg_type(t)[1]}._read(reader)"


def emit_py_class(msg: MsgDef) -> str:
    lines = [
        "@dataclass",
        f"class {msg.name}(Message):",
        f'    """{msg.package}/msg/{msg.name}."""',
        "",
    ]
    for constant in msg.constants:
        annotation, literal = py_const(constant)
        lines.append(f"    {constant.name}: ClassVar[{annotation}] = {literal}")
    if msg.constants:
        lines.append("")
    type_name = f'    __type_name__: ClassVar[str] = "{msg.package}/msg/{msg.name}"'
    lines += [type_name, ""]
    lines += [
        f"    {member.name}: {py_type(member)} = {py_default(member)}"
        for member in msg.members
    ]
    lines += ["", "    def _write(self, writer: CdrWriter) -> None:"]
    body = [line for member in msg.members for line in py_write(member, "        ")]
    lines += body or ["        pass"]
    lines += [
        "",
        "    @classmethod",
        f"    def _read(cls, reader: CdrReader) -> {msg.name}:",
    ]
    args = [f"{member.name}={py_read(member)}" for member in msg.members]
    lines += _py_call("return cls(", args, "        ") or ["        return cls()"]
    return "\n".join(lines)


def _py_order(msgs: list[MsgDef]) -> list[MsgDef]:
    """Messages with every nested type ahead of the messages using it."""
    by_key = {(m.package, m.name): m for m in msgs}
    ordered: list[MsgDef] = []
    placed: set[tuple[str, str]] = set()

    def visit(msg: MsgDef) -> None:
        key = (msg.package, msg.name)
        if key in placed:
            return
        placed.add(key)  # before recursing: a recursive definition cannot loop
        for member in msg.members:
            t = member.ros_type
            if t not in PRIM and t != "string" and split_pkg_type(t) in by_key:
                visit(by_key[split_pkg_type(t)])
        ordered.append(msg)

    for msg in sorted(msgs, key=lambda m: (m.package, m.name)):
        visit(msg)
    return ordered


def emit_py_module(msgs: list[MsgDef]) -> str:
    """The pyrcllite codecs module (python/pyrcllite/_types.py) for ``msgs``."""
    ordered = _py_order(msgs)
    classes = [emit_py_class(msg) for msg in ordered]
    sources = "".join(f"  {msg.package}/msg/{msg.name}.msg\n" for msg in ordered)
    needs_field = any(
        py_default(member).startswith("field(")
        for msg in ordered
        for member in msg.members
    )
    imports = (
        "from dataclasses import dataclass, field"
        if needs_field
        else "from dataclasses import dataclass"
    )
    names = [msg.name for msg in ordered]
    types = _py_call("GENERATED_TYPES: tuple[type[Message], ...] = (", names, "")
    return (
        _PY_MODULE_HEAD
        + sources
        + '"""\n\n'
        + "from __future__ import annotations\n\n"
        + imports
        + "\nfrom typing import ClassVar\n\n"
        + "from ._cdr import CdrReader, CdrWriter, Message\n\n"
        + "# Each method moves the field its line names.\n"
        + "# pylint: disable=missing-function-docstring,protected-access,"
        + "unused-argument\n\n\n"
        + "\n\n\n".join(classes)
        + "\n\n\n"
        + "\n".join(types)
        + "\n"
    )


def package_of(path: str) -> str:
    """The ROS package a definition file lives in: <package>/msg|srv/<Name>."""
    parts = os.path.normpath(path).replace(os.sep, "/").split("/")
    if len(parts) < 3 or parts[-2] not in ("msg", "srv"):
        raise ValueError(f"{path}: not <package>/msg|srv/<Name>; pass --package")
    return parts[-3]


def generate_python(paths: list[str]) -> str:
    """The pyrcllite codecs module for the .msg files among ``paths``."""
    return emit_py_module([
        parse_msg(
            Path(p).read_text(encoding="utf-8"),
            package_of(p),
            snake_to_camel(os.path.basename(p)[:-4]),
        )
        for p in paths
        if p.endswith(".msg")
    ])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="rcllite .msg/.srv -> C++ generator")
    ap.add_argument(
        "--package",
        help="package of every file (default: the directory above each file's"
        " msg/ or srv/)",
    )
    ap.add_argument(
        "--files",
        nargs="+",
        required=True,
        help=".msg/.srv files (classified by extension)",
    )
    ap.add_argument(
        "--output",
        required=False,
        help="output root; headers land in <output>/rcllite_types/<package>/",
    )
    ap.add_argument(
        "--anchor",
        help="execroot path of the FIRST declared output header; when set,"
        " --output is derived by stripping its three path components and the"
        " --output argument is ignored.  Use this from genrules:"
        " $(location <first out>) -- accurate for root and external-repo"
        " packages alike.",
    )
    ap.add_argument(
        "--py-out",
        help="also write the pyrcllite codecs module for the .msg files",
    )
    args = ap.parse_args(argv)

    if not args.output and not args.anchor and not args.py_out:
        ap.error("one of --output/--anchor/--py-out is required")

    msgs: list[MsgDef] = []
    srvs: list[SrvDef] = []
    for fp in args.files:
        try:
            package = args.package or package_of(fp)
        except ValueError as exc:
            ap.error(str(exc))
        base = os.path.basename(fp)
        with open(fp, encoding="utf-8") as f:
            if base.endswith(".msg"):
                msgs.append(parse_msg(f.read(), package, snake_to_camel(base[:-4])))
            elif base.endswith(".srv"):
                srvs.append(parse_srv(f.read(), package, snake_to_camel(base[:-4])))
            else:
                print(f"warning: ignoring unknown file type: {fp}")

    if args.py_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.py_out)), exist_ok=True)
        with open(args.py_out, "w", encoding="utf-8", newline="\n") as f:
            f.write(emit_py_module(msgs))
        print(f"generated {args.py_out} ({len(msgs)} messages)")

    count = 0
    if args.output or args.anchor:
        if args.anchor:
            # a declared output is <pkg-bin-dir>/rcllite_types/<package>/<file>.hpp:
            # strip the three tail components to recover the package bin dir
            args.output = os.path.dirname(os.path.dirname(os.path.dirname(args.anchor)))
        for definition in [*msgs, *srvs]:
            package_dir = os.path.join(args.output, "rcllite_types", definition.package)
            os.makedirs(package_dir, exist_ok=True)
            path = os.path.join(package_dir, camel_to_snake(definition.name) + ".hpp")
            emit = {MsgDef: emit_msg_header, SrvDef: emit_srv_header}[type(definition)]
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(emit(definition))
            print("generated " + path)
            count += 1
        print(f"{args.package + ': ' if args.package else ''}{count} files generated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
