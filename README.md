# rcllite

English | [中文](README_CN.md)

A lightweight, cross-platform (Windows / Linux) ROS 2 compatible client library.
Ported after the layered architecture of
[ros2/rcl](https://github.com/ros2/rcl), [ros2/rmw](https://github.com/ros2/rmw)
and [ros2/rclcpp](https://github.com/ros2/rclcpp), keeping only the
communication core, and interoperating with standard ROS 2 nodes at the DDS
wire-protocol level.

```
+-----------------------------------------------------------+
|  User code (rclcpp-style API, namespace rcl::)         |
+-----------------------------------------------------------+
|  rcllite core     Node / Publisher / Subscription /        |
|                   Service / Client / Parameter / Executor  |
+-----------------------------------------------------------+
|  DDS abstraction  participant / writer / reader / QoS map  |
|                   + opaque CDR sertype/serdata (raw I/O)   |
+-----------------------------------------------------------+
|  Eclipse CycloneDDS 0.10.x  (pure C, replaceable)          |
+-----------------------------------------------------------+
|  vila (base deps: vila::Logger logging / vila::Status err) |
+-----------------------------------------------------------+
```

## Interoperability with standard ROS 2 nodes

The following matrix has been **verified item by item between ros:humble
(Docker, RMW_IMPLEMENTATION=rmw_cyclonedds_cpp) and a rcllite Linux build**:

| Feature | Requirement | Verified result |
|---|---|---|
| Topic pub/sub | any rmw | ✅ rcllite talker → `ros2 topic echo`; `ros2 topic pub` → rcllite listener |
| Service request/response | `rmw_cyclonedds_cpp` | ✅ `ros2 service call /add_two_ints` → rcllite server (21+21=42); rcllite client → ROS 2 demo server (41+1=42) |
| Parameter | `rmw_cyclonedds_cpp` | ✅ `ros2 param list/get/set` directly on rcllite nodes; remote `set` takes effect locally |
| `ros2 node list` | `rmw_cyclonedds_cpp` | ✅ nodes visible (implements the `ros_discovery_info` / `ParticipantEntitiesInfo` graph announcement protocol) |
| `ros2 topic list` / `service list` | any rmw | ✅ endpoints natively visible |

Notes:
- Topics use standard CDR (XCDR1/CDR-LE) with topic name `rt/<fqn>` and type
  name `pkg::msg::dds_::Name_`, identical across all rmw implementations.
- The service header mirrors rmw_cyclonedds byte for byte (8B client id +
  8B sequence). Service headers are inherently incompatible across ROS 2 rmw
  implementations (a known upstream limitation), hence interoperability is
  targeted at the CycloneDDS rmw.
- Node visibility implements the `rmw_dds_common` `ros_discovery_info`
  protocol (transient local). Note that the `Gid` field size varies by ROS 2
  release: **`char[24]` on humble, `char[16]` on iron/jazzy/rolling**. The
  interface definitions are pinned to the upstream humble branch
  (MODULE.bazel); to target jazzy/rolling, simply switch the
  `rmw_dds_common` pin to the matching branch (Gid is `char[16]`).
- Serialization follows the empirically observed rmw behavior: **sequence
  length prefixes are always 4-byte aligned** (uint32 aligns itself), while
  each element keeps its own natural alignment.
- The `ros2 node info` endpoint list is currently empty (per-entity GIDs are
  not reported).

## Building (Bazel)

Uses [bazelisk](https://github.com/bazelbuild/bazelisk) + Bazel 8.8.0 (version
pinned via `.bazelversion`), with Bzlmod managing dependencies: vila and
googletest come in via BCR / git_override; CycloneDDS 0.10.4 has no upstream
Bazel support, so its sources are pulled with `new_git_repository`
(`use_repo_rule`) and built by the BUILD files under `bazel/cyclonedds/`
(including the 4 cmake-generated public headers in `generated/dds/`).

```bash
bazelisk build //...          # all targets (libs + tests + examples + FFI shared lib)
bazelisk test //tests/...     # unit tests (mock ddsc, no network, all non-manual tests by default)
bazelisk run //examples:rcllite_talker
bazelisk run //examples/graph:abc_graph   # A→B→C pipeline (registry + topology executor)
```

Testing happens at two levels:

- **Unit tests** (run by default): the suites
  `client/executor/graph_executor/publisher/service/qos/names/dds_config/cdr/payload_pool/subscription`
  swap the CycloneDDS C API at link time via `tests/mock/mock_ddsc` — no
  sockets, no discovery, fully deterministic. They cover scenarios that are
  hard to reproduce reliably on a real network: async callbacks, timeout
  paths, error injection (write failures, malformed samples), dynamic executor
  attach/detach, QoS translation, topology config validation / registry
  instantiation, buffer reuse / message ownership, etc.
- **End-to-end tests** (`manual` tag, real network, run manually):
  `bazelisk test //tests:comms_test //tests:qos_e2e_test`
  covering full-stack communication (pub/sub, services, parameters) and QoS
  behavior (best-effort delivery, transient-local late-joiner replay) over a
  real RTPS loopback.

On Windows Bazel auto-detects MSVC; Linux/macOS use gcc/clang. The common
per-compiler flags (MSVC `/W4 /utf-8 /bigobj ...`, gcc/clang
`-Wall -Wextra -Wpedantic`) are centralized in `build_defs.bzl`. Code style:
`clang-format`, Google-based with an 88-column limit (`.clang-format`).

## Python bindings (pyrcllite)

A thin wrapper on TVM FFI (same mechanism as vila), covering four
capabilities — node init/spin, typed pub/sub, live graph sniffing, and
topology execution:

```bash
pip install apache-tvm-ffi            # FFI runtime (also needed by the Bazel build)
pip install -e ".[graph,launch]"      # optional: networkx graphs / PyYAML topology
bazelisk build //src/ffi:bundle       # binding shared library, staged in pyrcllite/_native/
```

```python
import pyrcllite

node = pyrcllite.Node("talker")  # visible to ros2 node list as soon as it comes up
node.spin_once(100)  # or node.spin() + node.cancel()

pub = node.create_publisher(pyrcllite.String, "/chatter")  # typed pub/sub:
pub.publish(pyrcllite.String(data="hello"))  # CDR codecs mirror the C++ wire

with pyrcllite.GraphMonitor() as m:  # sniff the live graph
    m.save("graph.json")
with pyrcllite.GraphExecutor(
    "topology.yaml"
) as e:  # bring up a whole topology in one process
    e.spin_once(100)
```

- **Pub/sub**: `create_publisher` / `create_subscription` with the shipped
  message codecs (`std_msgs` Empty/String, `geometry_msgs` PoseStamped /
  TransformStamped, `sensor_msgs` Image / CameraInfo / CompressedImage /
  PointCloud2, `nav_msgs` OccupancyGrid / MapMetaData) and `QoS` (depth / reliable / transient-local latch);
  `init_dds(tcp_port, peers, domain_id)` fixes an all-TCP topology before
  the first node.  The newer codecs are generated by
  `tools/msg_codegen.py` from the same `.msg` files as the C++
  `rcllite_types` headers.  Interoperates with ROS 2 and rcllite C++ peers
  bidirectionally; callbacks run on the spin thread, `publish` from any
  thread.
- **GraphMonitor** / `python -m pyrcllite`: passively observes all rcllite /
  ROS 2 nodes on the domain (fusion of DDS built-in topics +
  `ros_discovery_info` + `rt/rosout`), producing a directed data-flow graph
  (JSON / networkx GraphML) and node logs.
- **GraphExecutor**: reads a full topology config (a "grand collection" of
  node.yamls) and brings up every node in this process (parameters / pub /
  sub / QoS / publish rate); the `class` field instantiates behavior node
  classes registered via `RCLLITE_REGISTER_NODE` (constructor behavior +
  config assembly layered on top).

See [python/README.md](python/README.md) for details. The C++ glue lives in
`src/ffi/rcllite_ffi.cpp`, the observer in `src/rcllite/graph.hpp`, the
topology executor in `src/rcllite/graph_executor.hpp`, and the node registry
in `src/rcllite/node_registry.hpp`.

## Usage

```cpp
#include "rcllite/rcllite.hpp"
#include "rcllite_types/rcl_interfaces/parameter.hpp"

int main()
{
  auto node = std::make_shared<rcl::Node>("talker");
  auto pub = node->create_publisher<rcl_interfaces::msg::Parameter>("chatter");

  rcl_interfaces::msg::Parameter msg;
  msg.name = "hello";
  pub->publish(msg);

  // When subscribers may not exist yet (volatile QoS samples written while
  // no reader is matched never reach late joiners — transient-local do):
  pub->wait_for_subscribers();                           // block until the first subscriber matches
  bool sent = pub->publish(msg, std::chrono::seconds(1)); // backpressure: false = timed out, nothing written

  // Flow control between topics: the publisher stops instead of overwriting its
  // keep-last window, paired with a reader that refuses new samples once its
  // own bound is full.  Use a deadline, never wait_forever: a dead consumer
  // would park the publisher for good.
  auto frames =
    node->create_publisher<rcl_interfaces::msg::Parameter>(
      "frames", rcl::QoS().keep_last(4).wait_for(std::chrono::seconds(30)));
  node->create_subscription<rcl_interfaces::msg::Parameter>(
    "frames", [](const auto & m) { /* ... */ },
    rcl::QoS().refuse_when_full(4));  // continuous streams only
  // false = the 30 s ack deadline expired, nothing written.  A full *local*
  // (same-process) reader instead fails the write: delivery is retried for at
  // most ~1 s (reliability max_blocking_time is pinned at 1 s), then publish
  // throws rcl::Error and the sample is not written -- catch it.
  try {
    if (!frames->publish(msg)) { /* 30 s without an ack: dropped, keep going */ }
  } catch (const rcl::Error &) { /* local reader still full after ~1 s */ }

  node->create_subscription<rcl_interfaces::msg::Parameter>(
    "echo", [](const rcl_interfaces::msg::Parameter & m) { /* ... */ });

  // Keep a sample without copying it: a callback that takes a shared_ptr owns
  // the message, may hold it for as long as it needs and drop it on any
  // thread (queue it for a worker, for instance).
  node->create_subscription<rcl_interfaces::msg::Parameter>(
    "frames", [](std::shared_ptr<const rcl_interfaces::msg::Parameter> m) {
      /* queue std::move(m) ... */
    });

  rcl::spin(node);   // or assemble your own Executor
}
```

Services and parameters:

```cpp
auto server = node->create_service<rcl_interfaces::srv::GetParameters>(
  "get_parameters",
  [](const auto & req) {
    rcl_interfaces::srv::GetParameters::Response resp;
    /* fill in resp.values ... */
    return resp;
  });

auto client = node->create_client<rcl_interfaces::srv::GetParameters>("get_parameters");
client->wait_for_service();
auto resp = client->call(req);            // synchronous (requires spinning in another thread)
client->async_send_request(req, on_resp); // asynchronous (callback on the executor thread)

node->declare_parameter("speed", int64_t{42});
node->set_parameter("speed", rcl::param::to_value(int64_t{7}));
long speed = node->get_parameter<int64_t>("speed");
```

`examples/` contains a talker / listener / GetParameters server and client /
parameter demos.

## Node lifecycle hooks (`on_init` / `on_deinit`)

This is rcllite's own node lifecycle, **not** ROS 2 managed lifecycle (the
`rclcpp_lifecycle` state machine and its `/change_state` services are still
unsupported).  `GraphExecutor` calls two hooks per node and finalizes the graph
in a deterministic, feeder-first order, so a pipeline can flush its final
results downstream.

```cpp
class NodeB : public rcl::Node {
 public:
  NodeB(const std::string& name, const std::string& ns) : rcl::Node(name, ns) {}

  // Wire endpoints here: called once per node, in topology order, after every
  // node is constructed and before anything streams.
  void on_init() override {
    pub_ = create_publisher<rcl_interfaces::msg::Parameter>("sum");
    create_subscription<rcl_interfaces::msg::Parameter>(
        "counter", [this](const rcl_interfaces::msg::Parameter& m) { /* ... */ });
    worker_ = std::thread([this] { run(); });
  }

  // Finalize here: write artifacts, publish the final latches, and return
  // only once every output is out.
  void on_deinit() override {
    stop_ = true;
    worker_.join();  // safe: the batch was already reported
    rcl_interfaces::msg::Parameter final_msg;  // every feeder already finalized
    final_msg.name = "final";
    pub_->publish(final_msg);
  }

 private:
  void run() {
    if (!wait_graph_active()) return;  // false = the graph is unwinding
    while (!stop_) { /* stream ... */ }
    mark_batch_finished();  // any thread; this is what unlocks on_deinit
  }

  std::shared_ptr<rcl::Publisher<rcl_interfaces::msg::Parameter>> pub_;
  std::thread worker_;
  std::atomic<bool> stop_{false};
};
RCLLITE_REGISTER_NODE(NodeB);

rcl::GraphExecutor exec(R"({"nodes": [{"name": "b", "class": "NodeB"}]})");
exec.set_on_finished([] { /* every class node's on_deinit returned */ });
std::thread spinner([&exec] { exec.spin(); });
```

- **`on_init()`** runs on the thread that constructs the `GraphExecutor`, once
  per node, in topology order, before any publisher starts and before the graph
  is declared active.  The endpoints declared by then (constructor or
  `on_init`) are what the finish order sees.  A throw unwinds the whole graph:
  parked workers are released and the constructor rethrows `rcl::Error`.
- **`on_deinit()`** runs on its own thread — never the spin thread, which keeps
  dispatching — so treat it as concurrent with callbacks still in flight.  A
  throw is logged and the node still counts as finished; the graph continues.
- Both hooks default to no-ops.  A node that never calls
  `mark_batch_finished()` never finalizes, and neither do its consumers.
- **`wait_graph_active()`** parks a streaming worker until every `on_init` ran
  (`false` = the graph is unwinding, exit without streaming).
  **`mark_batch_finished()`** reports this node's batch complete (any thread,
  repeats ignored).  **`request_graph_shutdown()`** only notifies the host
  (`GraphExecutor::set_on_shutdown`); the host still calls `cancel()`.  With no
  `LifecycleSink` installed (a standalone node outside `GraphExecutor`) they
  degrade to a logged no-op / immediate `true`, so unhosted nodes never hang.
- **Finish order is feeder-first.**  Only nodes instantiated through the
  topology `class` field take part.  `b` feeds `c` when `c` subscribes a topic
  `b` publishes, read from the endpoints the nodes declared with
  `create_publisher` / `create_subscription` — no discovery, and config-driven
  raw endpoints, the plumbing topics (`/parameter_events`,
  `/ros_discovery_info`, `/rosout`) and self-edges do not count; the graph is
  fixed when construction ends.  A node's `on_deinit` starts once it has
  reported its batch **and** every feeder's `on_deinit` has returned, so report
  order is irrelevant and subscriptions already hold the feeders' finals.
  Mutually wired cycles collapse into one unit (Tarjan SCC) whose members
  deinit together, and a unit counts as done only when every member finished.
  A topology-level `"deinit_drain"` (seconds, default `0.3`) sleeps before each
  `on_deinit` so in-flight samples land.
- Scheduling passes run on the executor's spin thread through a
  guard-triggered waitable — there is no private scheduler thread.
  `set_on_finished` fires once when every class node's `on_deinit` has
  returned; `finished()` reports the same state.

## Message types

- **Official interfaces are generated at build time**: `builtin_interfaces`,
  `rcl_interfaces` (all msg/srv needed by parameters), `rosgraph_msgs`,
  `rmw_dds_common` (graph announcement). The `.msg`/`.srv` sources are pulled
  straight from upstream by Bazel via `new_git_repository` (pinned to the
  humble branch); the `rcllite_msg_library` rule in `bazel/rules/msg.bzl`
  (analogous to rules_proto) invokes `tools/msg_codegen.py` to generate C++
  headers on the fly — **the repo commits no .msg copies or generated
  headers**. The Python interpreter uses the rules_python hermetic
  toolchain, with no reliance on the host.
- To generate types for other interface packages (to interop with the
  corresponding ROS 2 release):

```python
# msg/BUILD.bazel
load("//bazel/rules:msg.bzl", "rcllite_msg_library")

rcllite_msg_library(
    name="my_pkg",
    package="my_pkg",
    files=["@my_interfaces//:my_pkg/msg/MyType.msg"],
    deps=[":builtin_interfaces"],  # nested type dependencies
)
```

The generated headers provide CDR serialization byte-for-byte identical to
ROS 2 (nested structs, fixed/variable-size arrays, bounded sequences,
default values). `wstring` is not supported yet.

## Threading model

- `Publisher::publish` / `Client::async_send_request` may be called from any
  thread; the blocking variants (`publish(msg, timeout)`,
  `wait_for_subscribers`, a QoS wait policy) additionally stall the calling
  thread.  The ack wait is transport-level: a reader that receives and
  enqueues a sample acks it, so a downstream node that moves work into its own
  bounded queue is paced only by network/reader stalls, not by that queue —
  unless the reader itself is bounded with `refuse_when_full()`, which withholds
  the ack once its box is full and is what the paired wait keys on.
- Callbacks (subscriptions, services, parameter services) are dispatched on
  the `Executor::spin` thread; within a single executor callbacks are
  naturally serialized — no locking needed.
- Writes issued from inside a callback (a `publish` or an `async_send_request`
  in a subscription/service callback) are not written on the spin thread: the
  serialized payload is copied into a buffer pooled by that executor and queued
  to the executor's own FIFO writer thread (one per `Executor`, started on the
  first queued write).  `publish` returns `true` as soon as the sample is
  queued and never blocks the spin thread — which is what keeps a callback from
  deadlocking against a full `refuse_when_full()` reader that only the spin
  thread can drain.  Consequences: a queued write that later fails or times out
  under a QoS wait policy is only logged on the writer thread (the callback
  cannot observe it), that backpressure now paces the writer thread instead of
  the callback, and queue order is preserved per executor while writes from
  other threads may interleave.  Service replies bypass the queue and are
  written directly on the spin thread.
- Executor teardown runs no callbacks: `~Executor` keeps discarding incoming
  samples on the attached readers until the queued writes have drained, then
  stops and joins the writer thread — queued writes are flushed rather than
  dropped, but teardown blocks until the writer goes idle and samples received
  meanwhile never reach their callbacks.
- A subscription callback takes either `const T&`, valid for the duration of
  the call only (the sample is deserialized into a scratch message the
  subscription reuses for every sample, so `deserialize` has to assign every
  field — the generated code does), or `std::shared_ptr<const T>`, which it
  may keep and drop on any thread: keeping a sample then costs a reference
  count instead of a copy, and rcllite recycles the message once the last
  holder lets go.
- Serialization buffers are reused, which changes nothing on the wire and
  only removes the allocation and first-touch page faults of a fresh buffer
  per sample: `publish` serializes into a buffer kept per publishing thread
  (released after the write above 128 MiB), and sample payloads are recycled
  through a process-wide pool with a 256 MiB idle budget.  A callback write
  queued to the writer thread adds one payload copy, taken from a per-executor
  pool of at most 8 buffers (each at most 16 MiB retained).
- Synchronous `Client::call` requires the executor to spin in another thread.

## QoS subset

`rcl::QoS` supports reliability (reliable/best-effort), durability
(volatile/transient-local), history (keep-last N / keep-all); the presets
match `rmw_qos_profile_default/sensor_data/parameters/parameter_events/services`.
`wait_forever()` / `wait_for()` add publisher flow control: when the keep-last
window is full the write blocks until the readers acknowledge (reliable +
keep-last only; it is a local policy, not a DDS wire property).
`refuse_when_full(n)` is the reader-side half: keep-all + resource limits, so
the reader holds at most n samples and rejects the rest instead of overwriting.
Readers only; continuous streams only (one-shot notifications — done,
calibration, model paths — must stay keep-last so late joiners still see them),
and always paired with `wait_for()`: a stalled consumer parks the publisher's
ack wait until the deadline, and because the link is TCP it holds up every other
topic on that connection, not just this one.
A full **local** (same-process) reader costs at most about a second of delivery
retry per write: rcllite pins the reliability `max_blocking_time` at 1 s
(`make_dds_qos`, `src/rcllite/dds/entities.cpp`).  When such a reader — a full
`refuse_when_full()` box, say — rejects a sample, CycloneDDS retries the delivery
inside the write for at most about a second; at the cap `dds_writecdr` fails, so
`publish` **throws `rcl::Error`** and the sample is not written (it does not
return false).  The cap does not touch the ack-based wait of `wait_for()` /
`wait_forever()` (`dds_wait_for_acks`), which keeps its own deadline, or none:
`publish` still returns false, writing nothing, when that wait expires.
deadline, lifespan and liveliness are not implemented.

## Directory layout

```
src/rcllite/          headers and implementations side by side; includes start at rcllite/
                      (cdr, node, publisher, subscription, service, client,
                       parameter, executor, qos, names, msg_traits,
                       exception, logging; dds/ is the CycloneDDS abstraction layer)
msg/                  Bazel generation targets for official ROS 2 interfaces (rcllite_msg_library)
bazel/rules/msg.bzl   .msg/.srv → C++ build-time generation rule (analogous to rules_proto)
build_defs.bzl        common compile flags (Windows MSVC / gcc/clang)
bazel/cyclonedds/     Bazel build of CycloneDDS (new_git_repository sources + generated headers + ddsc lib)
tools/msg_codegen.py  .msg/.srv → C++ generator (hermetic python build)
tools/debug_raw.cpp   raw DDS topic packet-capture debug tool (hexdump of CDR payloads)
tests/mock/           link-time mock ddsc (network isolation for unit tests)
examples/ tests/      examples and tests (gtest unit=mock; end-to-end=manual tag)
```

## Known limitations

- Services/parameters interoperate only with `rmw_cyclonedds_cpp` nodes (see
  the table above; a cross-rmw limitation of ROS 2 itself).
- The `ros2 node info` endpoint list is empty (the graph announcement does
  not report entity GIDs).
- No actions, ROS 2 managed lifecycle (lifecycle nodes / `rclcpp_lifecycle`
  state machine), timers, user-exposed guards, or intra-process communication.
  rcllite does provide its own node lifecycle hooks (`on_init` / `on_deinit`)
  with a `GraphExecutor`-driven finish order — see "Node lifecycle hooks"
  above.
- Messages carry no DDS key; advanced DDS features such as content filtering
  are not exposed.
- Bound to CycloneDDS 0.10.x (the sertype interface changed in 0.11+;
  adaptation is left for later).
- `wstring` types are unsupported (codegen skips them with a warning).

## Docker interop test environment (reproduction)

```bash
docker network create rosnet
docker run -d --name ros2test --network rosnet ros:humble sleep infinity
docker exec ros2test bash -c "apt-get update -qq && apt-get install -y -qq \
  ros-humble-rmw-cyclonedds-cpp ros-humble-demo-nodes-cpp"
# rcllite side (Linux build):
docker run -d --name rclbuild --network rosnet ros:humble sleep infinity
# ... copy the sources in, bazelisk build //..., then run examples/ on both sides
# On the ROS 2 side remember: export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
```

Note: under Docker Desktop (Windows/WSL2) default NAT, **UDP between the
Windows host and containers does not work** (only container → host is
reachable one-way; vpnkit does not forward unpublished ports), so a native
Windows process and in-container ROS 2 cannot interoperate over DDS
directly; for cross-machine scenarios use a real network or run both sides
inside containers/WSL. All bidirectional interoperability in this repo's
matrix was performed on a docker bridge network.
