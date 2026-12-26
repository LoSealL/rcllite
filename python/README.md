# pyrcllite

Python bindings for [rcllite](../README.md), built on
[TVM FFI](https://github.com/apache/tvm-ffi) — the same mechanism vila uses.
Four areas are covered: **node initialization and execution** (creating a
node brings a ROS 2-visible participant onto the DDS graph, and the
executor calls keep it alive and processing), **typed pub/sub** (exchange
the shipped ROS 2 message types with ROS 2 / rcllite C++ peers),
**runtime graph sniffing** (observing all live nodes and saving the
directed data-flow graph), and **topology execution** (running every node
of a topology in one process with `GraphExecutor`).

## Setup

```bash
pip install apache-tvm-ffi            # FFI runtime (headers + libtvm_ffi)
bazelisk build //src/ffi:bundle      # the bindings shared library
```

`//src/ffi:rcllite_ffi` (also available as the `bundle` alias) builds
`//src/ffi:rcllite_ffi_lib` and copies it under its canonical name
(`rcllite_ffi.dll` / `librcllite_ffi.so`) into `python/pyrcllite/_native/` —
gitignored, and the place platform wheels bundle it from.  The loader searches `$RCLLITE_FFI_LIB`, then that
`_native/` directory next to the package, then the working directory (see
`pyrcllite/_ffi.py`).  To install the pure-Python package for development:

```bash
pip install -e .
```

## Usage

```python
import pyrcllite

node = pyrcllite.Node("talker")  # visible to `ros2 node list`
print(node.fully_qualified_name)  # /talker

node.spin_once(100)  # one wait-and-dispatch round

# Or block until cancelled from another thread:
import threading

spinner = threading.Thread(target=node.spin)
spinner.start()
...
node.cancel()  # Executor.cancel() semantics
spinner.join()

node.destroy()  # or use `with pyrcllite.Node(...) as n:`
```

## Pub / sub

Nodes exchange the shipped message types (`pyrcllite/messages.py`) with
rclpy-shaped `create_publisher` / `create_subscription`.  The FFI layer is
type-agnostic (raw CDR + ROS type name); the Python codecs mirror rcllite's
C++ serializer byte for byte, so the endpoints interoperate directly with
ROS 2 and rcllite C++ nodes — verified bidirectionally against the native
Windows C++ talker/listener.

```python
import pyrcllite

node = pyrcllite.Node("recon")
pub = node.create_publisher(pyrcllite.String, "/map", pyrcllite.QoS.latched())
sub = node.create_subscription(
    pyrcllite.Image, "/camera/color", on_image, pyrcllite.QoS(depth=30)
)
pub.publish(pyrcllite.String(data="out/map.ply"))
```

Shipped types: `Empty`, `String`, `PoseStamped`, `TransformStamped`,
`Image`, `CameraInfo`, `CompressedImage`, `PointCloud2`, `PointField`,
`OccupancyGrid`, `MapMetaData` (plus their nested structs in
`pyrcllite.messages`).  Passing anything
else raises `TypeError` up front — a wrong type name must fail loudly,
never silently never-match on the wire.

`CompressedImage`, `PointCloud2`, `PointField`, `OccupancyGrid` and
`MapMetaData` (with the `Time`, `Header`, `Point`, `Quaternion` and
`Pose` they nest) come from `pyrcllite/_types.py`, which
`tools/msg_codegen.py` generates from the same pinned upstream `.msg`
files as the C++ `rcllite_types` headers: one definition, two languages.
The generated classes only declare their fields plus a `__wire__` descriptor
(the `.msg` lines verbatim); `_cdr.py` walks it, so the wire rules live in
one place.  The file is committed because the pip package is built without
Bazel; `bazelisk test //tests:py_types_up_to_date` fails while it differs
from its sources.  To add a type, list its `.msg` (and those of the types
it nests) under `//python/pyrcllite:types_sources` and run
`bazelisk run //tests:py_types_update`.  The older codecs are still
hand-written in `messages.py`, to the same CDR rules.

- **QoS**: `QoS(depth, reliable, transient_local)`; `QoS.sensor_data()` /
  `QoS.latched()` presets.  Transient-local latches the **last** sample for
  late joiners regardless of depth (same one-sample discipline as the C++
  nodes).
- **Threading**: callbacks run on the thread calling `spin` / `spin_once`
  (TVM FFI releases the GIL around the spin and re-acquires it per
  callback).  `publish` may be called from any thread — including from
  inside a subscription callback; a raising Python callback is logged and
  skipped, it never kills the spin loop.
- **Ownership**: the node owns its endpoints (rclpy semantics) — dropping
  the return value of `create_*` is safe; the endpoint lives until
  `node.destroy()` (or its own explicit `destroy()`).
- Payloads cross the FFI as one copied `bytes` per message (2.7 MB rgb8
  frames measure a full 10 fps round-trip through DDS loopback).

### DDS configuration (`init_dds`)

By default participants follow `ROS_DOMAIN_ID` / `ROS_LOCALHOST_ONLY` and
standard discovery.  For an all-TCP topology (the locked-down deployment
recipe), call `init_dds` **before creating the first node**:

```python
pyrcllite.init_dds(tcp_port=7606, peers=["127.0.0.1:7601"], domain_id=0)
```

The node then listens on `tcp_port` and dials exactly `peers` — never list
a port that is not running (the node's own port is ignored if listed).  On
multi-NIC hosts `interface` (default `127.0.0.1`) pins which interface's
address is announced — unpinned, CycloneDDS picks its primary interface at
random and peerings fail non-deterministically.  Pass the LAN address
(e.g. `192.168.3.101`) when the peers live on other machines, `""` to
leave it to CycloneDDS.  An explicit `CYCLONEDDS_URI` in the environment
always wins over the generated config.

Runnable demo (in-process loopback + transient-local latch + optional TCP):

```bash
python python/examples/pub_sub.py
python python/examples/pub_sub.py --sub-only --topic /stlp_talk  # C++ interop
```

## Graph sniffing

`GraphMonitor` passively observes the whole domain — CycloneDDS built-in
topics for the endpoint ground truth, `ros_discovery_info` for ROS 2 node
names, `rt/rosout` for logs — without announcing itself.  It sees both
rcllite and standard ROS 2 nodes.

```python
from pyrcllite import GraphMonitor

with GraphMonitor() as monitor:
    import time

    time.sleep(3)  # let discovery settle
    snap = monitor.snapshot()  # dict: nodes/topics/services/edges/endpoints/logs
    monitor.save("graph.json")  # raw data
    monitor.save("graph.graphml", fmt="graphml")  # networkx DiGraph
```

Standalone capture (independent of any node code):

```bash
python -m pyrcllite --wait 5 --out graph.json
python -m pyrcllite -o graph.graphml -f graphml --logs 20
```

`edges` are directed data-flow links — `publisher node -> subscription
node` for topics (`kind: topic`), `client -> server` for services
(`kind: service`); plumbing topics (`ros_discovery_info`, `rt/rosout`,
`rt/parameter_events`) stay in the raw data but not in the edges.  The
`graphml`/`gexf`/`dot` formats need the `graph` extra
(`pip install -e ".[graph]"` — networkx only; `dot` is written directly, so
no Graphviz / pygraphviz installation is required).  `logs` carries the
latest `rt/rosout` records (ROS 2 peers; rcllite nodes do not publish
rosout).

## Topology execution (GraphExecutor)

`GraphExecutor` runs a **complete topology** — every node's concrete
configuration, the "node.yaml 大合集" — inside one process.  The C++ side
(`src/rcllite/graph_executor.hpp`) parses the topology, creates every node,
parameter, publisher and subscription, and drives them all on one shared
executor: equivalent to each node executing its own config separately, just
co-located (communication still crosses DDS loopback — no intra-process path).

```python
from pyrcllite import GraphExecutor

with GraphExecutor("topology.yaml") as executor:
    executor.spin_once(100)
    print(executor.status())  # per-endpoint published/received counters
```

Accepts a `.yaml`/`.json` file path, YAML/JSON text, or a dict.  YAML needs
the `launch` extra (`pip install -e ".[launch]"`).  The schema is documented
in `pyrcllite/executor.py`; a runnable demo lives in
`python/examples/topology.yaml`:

```bash
python python/examples/run_topology.py python/examples/topology.yaml 5
```

Publishers write raw CDR (`payload_hex`, encapsulation header included) — a
typed ROS 2 / rcllite peer deserializes them normally (verified against the
real C++ listener).  Subscriptions count samples without deserializing — the
topology carries structure, not behavior.  Services are not in the schema
yet.

### Behavior-carrying node classes (`class` field)

Structure-only nodes are skeletons; to run real behavior inside the same
process, register a `Node` subclass **in the hosting binary** with the
compile-time registry (vila's `GlobalFactoryRegistry` under the hood):

```cpp
class MyTalker : public rcl::Node {
 public:
  MyTalker(const std::string& name, const std::string& ns)
      : rcl::Node(name, ns) { /* typed pubs/subs, callbacks... */ }
};
RCLLITE_REGISTER_NODE(my::MyTalker);   // rcllite/node_registry.hpp
```

and reference it in the topology (`class: my::MyTalker`); the constructor's
behavior runs, then config-driven parameters/endpoints are assembled on top.
Registration is static-initialization based, so the library holding it must
be built with `alwayslink = 1` and added to the deps of the hosting binary
(e.g. `//src/ffi:rcllite_ffi`).  Unknown class names are an error (never a
silent skeleton).  `pyrcllite.registered_node_classes()` lists the names
available in the loaded binary.  Nodes not linked in keep running as
separate processes and interop over the wire — the registry is compile-time
only, there is no dlopen/plugin loading by design.

## Layout

- `pyrcllite/_ffi.py` — locates and loads the FFI shared library.
- `pyrcllite/_native/` — the built FFI library (`bazelisk build //src/ffi:bundle`; gitignored).
- `pyrcllite/_cdr.py` — the CDR engine (`CdrWriter` / `CdrReader`, `Message`); the one place a declared field becomes bytes.
- `pyrcllite/_types.py` — generated message declarations: fields plus a `__wire__` descriptor (`bazelisk run //tests:py_types_update`).
- `pyrcllite/messages.py` — the message types pyrcllite ships: the generated
  ones re-exported plus the hand-written codecs.
- `pyrcllite/node.py` — the `Node` wrapper (create / spin / spin_once /
  cancel / destroy).
- `pyrcllite/executor.py` — the `GraphExecutor` (topology file → all nodes
  running in-process; `status()` counters).
- `pyrcllite/graph.py` — the `GraphMonitor` wrapper (snapshot / digraph /
  save).
- `pyrcllite/__main__.py` — the standalone capture CLI (`python -m pyrcllite`).
- `../src/rcllite/graph.hpp` — the C++ observer.
- `../src/rcllite/graph_executor.hpp` — the C++ topology executor.
- `../src/ffi/rcllite_ffi.cpp` — the C++ side (`TVM_FFI_DLL_EXPORT_TYPED_FUNC`).
- `examples/` — runnable demos.

## Lint / type check

Configs live in the root `pyproject.toml`: ruff (preview mode, line length
88), pyright and pylint.

```bash
ruff check python && ruff format --check python
pyright
pylint python
```
