# rcllite

[English](README.md) | 中文

轻量化、跨平台（Windows / Linux）的 ROS 2 兼容客户端库。参照
[ros2/rcl](https://github.com/ros2/rcl)、[ros2/rmw](https://github.com/ros2/rmw)
与 [ros2/rclcpp](https://github.com/ros2/rclcpp) 的分层架构移植，只保留通信核心，
在 DDS 线协议层面与标准 ROS 2 节点互通。

```
+-----------------------------------------------------------+
|  用户代码 (rclcpp 风格 API, namespace rcl::)            |
+-----------------------------------------------------------+
|  rcllite 核心层   Node / Publisher / Subscription /          |
|                  Service / Client / Parameter / Executor    |
+-----------------------------------------------------------+
|  DDS 抽象层       participant / writer / reader / QoS 映射    |
|                  + 不透明 CDR sertype/serdata (raw 读写)     |
+-----------------------------------------------------------+
|  Eclipse CycloneDDS 0.10.x  (纯 C, 可替换)                  |
+-----------------------------------------------------------+
|  vila (基础依赖: vila::Logger 日志 / vila::Status 错误码)     |
+-----------------------------------------------------------+
```

## 与标准 ROS 2 节点的互通性

以下矩阵已在 **ros:humble（Docker，RMW_IMPLEMENTATION=rmw_cyclonedds_cpp）与 rcllite Linux 构建
之间逐项实测通过**：

| 功能 | 互通条件 | 实测结果 |
|---|---|---|
| Topic 发布/订阅 | 任意 rmw | ✅ rcllite talker → `ros2 topic echo`；`ros2 topic pub` → rcllite listener |
| Service 请求/响应 | `rmw_cyclonedds_cpp` | ✅ `ros2 service call /add_two_ints` → rcllite server（21+21=42）；rcllite client → ROS 2 demo server（41+1=42） |
| Parameter | `rmw_cyclonedds_cpp` | ✅ `ros2 param list/get/set` 直接操作 rcllite 节点，远程 set 后本地生效 |
| `ros2 node list` | `rmw_cyclonedds_cpp` | ✅ 节点可见（实现 `ros_discovery_info` / `ParticipantEntitiesInfo` 图通告协议） |
| `ros2 topic list` / `service list` | 任意 rmw | ✅ 端点天然可见 |

说明：
- Topic 走标准 CDR（XCDR1/CDR-LE），topic 名 `rt/<fqn>`、类型名 `pkg::msg::dds_::Name_`，
  对所有 rmw 实现一致。
- Service 逐字节镜像 rmw_cyclonedds 的请求头（8B client id + 8B sequence）。ROS 2 各 rmw 的
  服务头本就互不兼容（官方已知限制），因此选择与 CycloneDDS rmw 互通。
- 节点可见性实现 `rmw_dds_common` 的 `ros_discovery_info` 协议（transient local）。注意
  `Gid` 字段大小随 ROS 2 版本不同：**humble 为 `char[24]`，iron/jazzy/rolling 为 `char[16]`**；
  接口定义 pin 在上游 humble 分支（MODULE.bazel），如需对接 jazzy/rolling，
  把 `rmw_dds_common` 的 pin 换到对应分支即可（Gid 为 `char[16]`）。
- 序列化遵循实测到的 rmw 行为：**序列长度前缀恒按 4 字节对齐**（uint32 自对齐），
  元素各自保持自身对齐。
- `ros2 node info` 的端点列表暂为空（未上报每实体的 GID）。

## 构建（Bazel）

使用 [bazelisk](https://github.com/bazelbuild/bazelisk) + Bazel 8.8.0（`.bazelversion` 固定版本），
Bzlmod 管理依赖：vila、googletest 经 BCR / git_override 引入；CycloneDDS 0.10.4 上游无 Bazel
支持，经 `new_git_repository`（`use_repo_rule`）拉取源码，由 `bazel/cyclonedds/` 下的
BUILD 编译（含 cmake 生成的 4 个公共头 `generated/dds/`）。

```bash
bazelisk build //...          # 全部目标（库 + 测试 + 示例 + FFI 共享库）
bazelisk test //tests/...     # 单元测试（mock ddsc，无网络，默认包含全部非 manual 测试）
bazelisk run //examples:rcllite_talker
bazelisk run //examples/graph:abc_graph   # A→B→C 流水线（registry + 拓扑执行器）
```

测试分两层：

- **单元测试**（默认运行）：
  `client/executor/graph_executor/publisher/service/qos/names/dds_config/cdr/payload_pool/subscription`
  各组测试通过 `tests/mock/mock_ddsc` 在链接级替换 CycloneDDS C API —— 无
  socket、无发现、完全确定性，可覆盖异步回调、超时路径、错误注入（写失败、
  畸形样本）、executor 动态挂载/摘除、QoS 翻译、拓扑配置校验/注册表实例化、
  缓冲区复用/消息所有权等难以在真实网络上稳定复现的场景。
- **端到端测试**（`manual` 标签，需真实网络，手动运行）：
  `bazelisk test //tests:comms_test //tests:qos_e2e_test`
  覆盖真实 RTPS 回环下的全栈通信（pub/sub、服务、参数）与 QoS 行为
  （best-effort 传输、transient-local 迟到订阅者重放）。

Windows 下 Bazel 自动探测 MSVC；Linux/macOS 使用 gcc/clang。各编译器的公共参数
（MSVC `/W4 /utf-8 /bigobj ...`，gcc/clang `-Wall -Wextra -Wpedantic`）集中在
`build_defs.bzl`。代码风格：`clang-format`，基于 Google、行宽 88（`.clang-format`）。

## Python 绑定（pyrcllite）

基于 TVM FFI（vila 同款机制）的薄封装，覆盖四块能力——节点初始化/执行、
类型化 pub/sub、运行图嗅探、拓扑执行：

```bash
pip install apache-tvm-ffi            # FFI 运行时（Bazel 构建也依赖它）
pip install -e ".[graph,launch]"      # 可选：networkx 出图 / PyYAML 拓扑
bazelisk build //src/ffi:bundle       # 绑定共享库（拷入 python/pyrcllite/_native/）
```

```python
import pyrcllite

node = pyrcllite.Node("talker")  # 上线即对 ros2 node list 可见
node.spin_once(100)  # 或 node.spin() + node.cancel()

pub = node.create_publisher(pyrcllite.String, "/chatter")  # 类型化 pub/sub：
pub.publish(pyrcllite.String(data="hello"))  # CDR 编解码与 C++ 线格式逐字节一致

with pyrcllite.GraphMonitor() as m:  # 嗅探运行图
    m.save("graph.json")
with pyrcllite.GraphExecutor("topology.yaml") as e:  # 单进程拉起整个拓扑
    e.spin_once(100)
```

- **Pub/sub**：`create_publisher` / `create_subscription` 配自带消息编解码
  （std_msgs Empty/String、geometry_msgs PoseStamped/TransformStamped、
  sensor_msgs Image/CameraInfo/CompressedImage/PointCloud2、nav_msgs
  OccupancyGrid/MapMetaData）与 `QoS`
  （depth / reliable / transient-local latch）；`init_dds(tcp_port, peers,
  domain_id)` 在首个节点前固定全 TCP 拓扑。新增的编解码由
  `tools/msg_codegen.py` 从与 C++ `rcllite_types` 头相同的 `.msg` 生成。
  与 ROS 2 / rcllite C++ 节点双向互通；回调在 spin 线程派发，`publish`
  可在任意线程调用。
- **GraphMonitor** / `python -m pyrcllite`：被动观察域上全部 rcllite / ROS 2
  节点（DDS 内建 topic + `ros_discovery_info` + `rt/rosout` 三路融合），输出
  有向数据流图（JSON / networkx GraphML）与节点日志。
- **GraphExecutor**：读取完整拓扑配置（node.yaml 大合集）在本进程内拉起全部
  节点（参数 / pub / sub / QoS / 发布节奏）；`class` 字段可实例化经
  `RCLLITE_REGISTER_NODE` 注册的行为节点类（构造行为 + 配置装配叠加）。

详见 [python/README.md](python/README.md);C++ 侧胶水在
`src/ffi/rcllite_ffi.cpp`，观察器在 `src/rcllite/graph.hpp`，拓扑执行器在
`src/rcllite/graph_executor.hpp`，节点注册表在
`src/rcllite/node_registry.hpp`。

## 使用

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

  // 订阅者可能尚未上线时（volatile QoS 下，无匹配 reader 时写出的样本
  // 不会被后来加入的订阅者收到；transient-local 本就能收到）：
  pub->wait_for_subscribers();                            // 阻塞直到首个订阅者匹配
  bool sent = pub->publish(msg, std::chrono::seconds(1)); // 背压：超时返回 false，未写入

  node->create_subscription<rcl_interfaces::msg::Parameter>(
    "echo", [](const rcl_interfaces::msg::Parameter & m) { /* ... */ });

  // 不拷贝就留住样本：回调参数是 shared_ptr 即拥有该消息，可长期持有、
  // 可在任意线程释放（例如投进工作线程的队列）。
  node->create_subscription<rcl_interfaces::msg::Parameter>(
    "frames", [](std::shared_ptr<const rcl_interfaces::msg::Parameter> m) {
      /* 入队 std::move(m) ... */
    });

  rcl::spin(node);   // 或自行组合 Executor
}
```

服务与参数：

```cpp
auto server = node->create_service<rcl_interfaces::srv::GetParameters>(
  "get_parameters",
  [](const auto & req) {
    rcl_interfaces::srv::GetParameters::Response resp;
    /* 填充 resp.values ... */
    return resp;
  });

auto client = node->create_client<rcl_interfaces::srv::GetParameters>("get_parameters");
client->wait_for_service();
auto resp = client->call(req);            // 同步（需另一线程 spin）
client->async_send_request(req, on_resp); // 异步（executor 线程回调）

node->declare_parameter("speed", int64_t{42});
node->set_parameter("speed", rcl::param::to_value(int64_t{7}));
long speed = node->get_parameter<int64_t>("speed");
```

`examples/` 内含 talker / listener / GetParameters 服务端与客户端 / 参数演示。

## 节点生命周期钩子（`on_init` / `on_deinit`）

这是 rcllite 自有的一套节点生命周期，**不是** ROS 2 managed lifecycle
（`rclcpp_lifecycle` 状态机与 `/change_state` 服务仍不支持）。`GraphExecutor`
为每个节点调用两个钩子，并按确定性的 feeder-first 顺序收尾，让流水线能把最终
结果冲刷到下游。

```cpp
class NodeB : public rcl::Node {
 public:
  NodeB(const std::string& name, const std::string& ns) : rcl::Node(name, ns) {}

  // 在这里接端点：每个节点调用一次，按拓扑序，在全部节点构造完成后、
  // 任何数据开始流动之前。
  void on_init() override {
    pub_ = create_publisher<rcl_interfaces::msg::Parameter>("sum");
    create_subscription<rcl_interfaces::msg::Parameter>(
        "counter", [this](const rcl_interfaces::msg::Parameter& m) { /* ... */ });
    worker_ = std::thread([this] { run(); });
  }

  // 在这里收尾：落盘、发布最终 latch，且必须等所有输出发完才返回。
  void on_deinit() override {
    stop_ = true;
    worker_.join();  // 安全：batch 已上报
    rcl_interfaces::msg::Parameter final_msg;  // 所有 feeder 已收尾
    final_msg.name = "final";
    pub_->publish(final_msg);
  }

 private:
  void run() {
    if (!wait_graph_active()) return;  // false = 图正在展开，别再流
    while (!stop_) { /* 持续发布 ... */ }
    mark_batch_finished();  // 任意线程；它才会解锁 on_deinit
  }

  std::shared_ptr<rcl::Publisher<rcl_interfaces::msg::Parameter>> pub_;
  std::thread worker_;
  std::atomic<bool> stop_{false};
};
RCLLITE_REGISTER_NODE(NodeB);

rcl::GraphExecutor exec(R"({"nodes": [{"name": "b", "class": "NodeB"}]})");
exec.set_on_finished([] { /* 全部 class 节点的 on_deinit 已返回 */ });
std::thread spinner([&exec] { exec.spin(); });
```

- **`on_init()`** 在构造 `GraphExecutor` 的线程上执行，每个节点一次、按拓扑序，
  早于任何发布线程启动、也早于图被标记为 active。此时已声明的端点（构造函数
  或 `on_init` 里建的）就是结束顺序所依据的全部端点。抛异常会展开整张图：
  放行被 park 的工作线程，构造函数重新抛出 `rcl::Error`。
- **`on_deinit()`** 跑在它自己的线程上——绝不是 spin 线程（spin 仍在派发回调），
  因此要与仍在飞行中的回调按并发对待。抛异常只打日志，该节点仍算完成，图继续
  收尾。
- 两个钩子默认都是空实现。从不调用 `mark_batch_finished()` 的节点永远不会收尾，
  它的下游也一样。
- **`wait_graph_active()`** 把流式工作线程 park 到全部 `on_init` 跑完
  （`false` = 图正在展开，直接退出不要流）。**`mark_batch_finished()`** 上报本
  节点 batch 完成（任意线程，重复上报被忽略）。**`request_graph_shutdown()`**
  只是通知宿主（`GraphExecutor::set_on_shutdown`），宿主仍需自己 `cancel()`。
  没有装 `LifecycleSink` 时（`GraphExecutor` 之外的独立节点）它们退化成「打日志
  的空操作 / 立即返回 `true`」，无宿主的节点不会挂住任何东西。
- **结束顺序是 feeder-first。** 只有经拓扑 `class` 字段实例化的节点参与：`c`
  订阅了 `b` 发布的 topic 即 `b` feeds `c`，依据是节点用 `create_publisher` /
  `create_subscription` 声明的端点——不靠发现；配置驱动的裸端点、管线 topic
  （`/parameter_events`、`/ros_discovery_info`、`/rosout`）与自环都不算，且这张
  图在构造结束时即固定。节点的 `on_deinit` 启动条件是：自己已上报 batch **且**
  每个 feeder 的 `on_deinit` 都已返回——因此上报顺序无关，收尾时订阅里已经握着
  feeder 的最终样本。互相成环的接线会（Tarjan SCC）塌缩成一个单元，成员一起
  deinit，且只有全部成员完成才算该单元完成。拓扑级 `"deinit_drain"`（秒，默认
  `0.3`）会在每次 `on_deinit` 前先睡一会儿，让在途样本落地。
- 调度 pass 跑在 executor 的 spin 线程上（一个 guard 触发的 waitable），没有私有
  调度线程；`set_on_finished` 在全部 class 节点的 `on_deinit` 返回后触发一次，
  `finished()` 反映同一状态。

## 消息类型

- **官方接口在构建时生成**：`builtin_interfaces`、`rcl_interfaces`（参数所需全部 msg/srv）、
  `rosgraph_msgs`、`rmw_dds_common`（图通告）。`.msg`/`.srv` 原文由 Bazel 经
  `new_git_repository` 直接从上游拉取（pin 在 humble 分支），`bazel/rules/msg.bzl` 的
  `rcllite_msg_library` 规则（类比 rules_proto）调用 `tools/msg_codegen.py` 现场生成
  C++ 头 —— **仓库不提交任何 .msg 副本或生成头**，Python 解释器用 rules_python 的
  hermetic 工具链，不依赖宿主机。
- 为其它接口包生成类型（与对应 ROS 2 发行版互通）：

```python
# msg/BUILD.bazel
load("//bazel/rules:msg.bzl", "rcllite_msg_library")

rcllite_msg_library(
    name="my_pkg",
    package="my_pkg",
    files=["@my_interfaces//:my_pkg/msg/MyType.msg"],
    deps=[":builtin_interfaces"],  # 嵌套类型依赖
)
```

生成的头文件提供与 ROS 2 逐字节一致的 CDR 序列化（含嵌套结构体、定长/变长数组、
有界序列、默认值）。`wstring` 暂不支持。

## 线程模型

- `Publisher::publish` / `Client::async_send_request` 可在任意线程调用；
  阻塞变体（`publish(msg, timeout)`、`wait_for_subscribers`）会停住调用线程。
- 回调（订阅、服务、参数服务）统一在 `Executor::spin` 的线程内派发，
  单 executor 内回调天然串行，无需加锁。
- 回调内发出的写（订阅/服务回调里的 `publish`、`async_send_request`）不在
  spin 线程直接写：序列化后的载荷拷贝进该 executor 的缓冲池，排入**每
  Executor 一个的 FIFO 写线程**（首次入队时启动）。`publish` 入队即返回
  true、绝不阻塞 spin 线程——这正是回调不再与「只有 spin 线程能排空」的
  `refuse_when_full()` reader 互等的原因。后果：入队后的写若失败或在 QoS
  wait 策略下超时，只在写线程打日志（回调拿不到），该背压作用在写线程而非
  回调上；每 executor 内保持入队顺序，其他线程的写可能与之交错。服务应答
  不入队，仍在 spin 线程直接写。
- Executor 析构期间不派发回调：`~Executor` 持续丢弃各 reader 收到的样本，
  直到挂起写排空，再停并 join 写线程——挂起写是被写完而非丢弃，但 teardown
  会阻塞到写线程空闲，其间收到的样本不会触发回调。
- 订阅回调两种签名：`const T&` 只在回调期间有效（样本反序列化进订阅自己
  复用的 scratch，故 `deserialize` 必须给每个字段赋值——生成代码满足）；
  `std::shared_ptr<const T>` 可留存、可在任意线程释放，留存只加引用计数、
  不再拷贝，最后一个持有者放手后消息由 rcllite 回收。
- 序列化缓冲会复用，线协议不变，只省掉每个样本「新分配 + 首次缺页」：
  `publish` 用每线程一份的缓冲（超过 128 MiB 写完即还），样本载荷走进程级
  空闲表（空闲预算 256 MiB）。回调内入队的写会多做一次载荷拷贝，缓冲取自
  每 executor 的小池（最多 8 个，每个最多保留 16 MiB）。
- 同步 `Client::call` 需要 executor 在另一线程 spin。

## QoS 子集

`rcl::QoS` 支持 reliability（reliable/best-effort）、durability
（volatile/transient-local）、history（keep-last N / keep-all），预设值与
`rmw_qos_profile_default/sensor_data/parameters/parameter_events/services` 一致。
`wait_forever()` / `wait_for()` 是 publisher 侧流控：keep-last 窗口满时，写
阻塞到 reader 确认为止（仅 reliable + keep-last；是本地策略，不是 DDS 线协议
属性）。`refuse_when_full(n)` 是 reader 侧的另一半：keep-all + resource
limits，reader 最多持有 n 个样本，其余拒收而不是覆盖。只用于 reader、只用于
连续流（一次性通知——done、标定、模型路径——必须保持 keep-last，否则后加入者
拿不到），且总是与 `wait_for()` 配对：消费者停住会把 publisher 的 ack 等待
拖到 deadline，而且因为链路是 TCP，同一连接上的其他 topic 也会被一起拖住。
写满的**本地**（同进程）reader 每次写最多只耗约 1 s 的投递重试：rcllite 把
reliability 的 `max_blocking_time` 固定封顶 1 s（`make_dds_qos`，
`src/rcllite/dds/entities.cpp`）。这类 reader（例如写满的 `refuse_when_full()`
盒）拒收样本时，CycloneDDS 在写调用内最多重试投递约 1 s，到点 `dds_writecdr`
失败——`publish` **抛 `rcl::Error`**、样本不写入（不是返回 false）。这个上限
不影响 `wait_for()` / `wait_forever()` 的 ack 流控（`dds_wait_for_acks`）：
那次等待仍按自己的 deadline 走（`wait_forever()` 没有 deadline），超时后
`publish` 依旧返回 false 且不写入。
deadline、lifespan、liveliness 未实现。

## 目录结构

```
src/rcllite/          头文件与实现同目录；include 路径从 rcllite/ 起
                      （cdr, node, publisher, subscription, service, client,
                       parameter, executor, qos, names, msg_traits,
                       exception, logging；dds/ 为 CycloneDDS 抽象层）
msg/                  官方 ROS 2 接口的 Bazel 生成目标（rcllite_msg_library）
bazel/rules/msg.bzl   .msg/.srv → C++ 构建时生成规则（类比 rules_proto）
build_defs.bzl        公共编译参数（Windows MSVC / gcc/clang）
bazel/cyclonedds/     CycloneDDS 的 Bazel 构建（new_git_repository 源码 + 生成头 + ddsc 库）
tools/msg_codegen.py  .msg/.srv → C++ 生成器（hermetic python 构建）
tools/debug_raw.cpp   裸 DDS topic 抓包调试工具（hexdump CDR 载荷）
tests/mock/           链接级 mock ddsc（单元测试隔离网络用）
examples/ tests/      示例与测试（gtest 单元=mock；端到端=manual 标签）
```

## 已知限制

- 服务/参数仅与 `rmw_cyclonedds_cpp` 节点互通（见上表，ROS 2 本身的跨 rmw 限制）。
- `ros2 node info` 端点列表为空（图通告未上报实体 GID）。
- 无 action、ROS 2 managed lifecycle（lifecycle node 状态机 / `rclcpp_lifecycle`）、
  timers、guards 对用户暴露、进程内(intra-process)通信。rcllite 自有一套节点
  生命周期钩子（`on_init` / `on_deinit`）与 GraphExecutor 驱动的结束顺序，见上文
  「节点生命周期钩子」。
- 消息不携带 DDS key；内容过滤等 DDS 高级特性未暴露。
- 绑定 CycloneDDS 0.10.x（0.11+ 的 sertype 接口有变化，适配留作后续）。
- `wstring` 类型不支持（codegen 跳过并告警）。

## Docker 互通测试环境（复现）

```bash
docker network create rosnet
docker run -d --name ros2test --network rosnet ros:humble sleep infinity
docker exec ros2test bash -c "apt-get update -qq && apt-get install -y -qq \
  ros-humble-rmw-cyclonedds-cpp ros-humble-demo-nodes-cpp"
# rcllite 侧（Linux 构建）：
docker run -d --name rclbuild --network rosnet ros:humble sleep infinity
# ... 拷入源码后 bazelisk build //...，然后两侧各跑 examples/ 即可
# ROS 2 侧记得：export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
```

注意：Docker Desktop (Windows/WSL2) 默认 NAT 下 **Windows 宿主 ↔ 容器的 UDP 不通**
（仅容器 → 宿主单向可达，vpnkit 不转发未发布端口），因此 Windows 原生进程与容器内
ROS 2 无法直接 DDS 互通；跨机场景请用真实网络或两侧均在容器/WSL 内。本仓库的双向
互通矩阵均在 docker bridge 网络内完成。
