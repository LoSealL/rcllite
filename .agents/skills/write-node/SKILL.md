---
name: write-node
description: 用 C++ 编写新的 rcllite 节点：publisher/subscription/service/client/parameter/executor 的 API 用法、行为节点类注册（RCLLITE_REGISTER_NODE）、GraphExecutor 拓扑执行、节点生命周期钩子（on_init/on_deinit 与 feeder-first 结束顺序）、BUILD 目标写法与线程模型。当需要新建可执行节点、给 examples 加示例、或解释 rcllite C++ API 用法时使用。
---

# 编写新的 C++ 节点

## 骨架

所有实体在 `rcllite/rcllite.hpp` 一个伞头里；消息类型 include 路径为
`rcllite_types/<package>/<snake_case_name>.hpp`。

```cpp
#include <cstdio>

#include "rcllite/rcllite.hpp"
#include "rcllite_types/rcl_interfaces/parameter.hpp"

int main() {
  auto node = std::make_shared<rcl::Node>("my_node");  // 上线即对 ros2 node list 可见

  // ... create_publisher / create_subscription / create_service / create_client ...

  rcl::spin(node);        // 阻塞直到进程退出（无显式 shutdown）
  return 0;
}
```

参考实现：`examples/talker.cpp`（pub）、`examples/listener.cpp`（sub）、
`examples/service_server.cpp`（srv）、`examples/service_client.cpp`、
`examples/parameters_demo.cpp`（param + Executor）、
`examples/graph/abc_graph.cpp`（行为节点类 + 拓扑执行器流水线）。

## 各实体的 API

**Publisher / Subscription**（模板参数为生成的消息结构体）：

```cpp
auto pub = node->create_publisher<rcl_interfaces::msg::Parameter>("chatter");
rcl_interfaces::msg::Parameter msg;
msg.name = "hello";
pub->publish(msg);                                    // 可在任意线程调用

// 订阅者可能尚未上线时（volatile QoS 下，无匹配 reader 时写出的样本
// 不会被后来的订阅者收到；transient-local 本就能收到，无需此 API）：
pub->wait_for_subscribers();                          // 阻塞直到首个订阅者匹配（默认 10s 超时）
bool ok = pub->publish(msg, std::chrono::seconds(1)); // 背压：无订阅者则等待；超时返回 false 且不写入，消息留在调用方
pub->get_subscription_count();                        // 当前匹配的订阅者数

node->create_subscription<rcl_interfaces::msg::Parameter>(
    "chatter", [](const rcl_interfaces::msg::Parameter& m) { /* ... */ });   // m 只在回调期间有效

// 需要留存样本时用 shared_ptr 回调：只加引用计数，不拷贝；可持有任意久、
// 可在任意线程释放（入队给工作线程等）。
node->create_subscription<rcl_interfaces::msg::Parameter>(
    "frames", [](std::shared_ptr<const rcl_interfaces::msg::Parameter> m) {
      /* queue.push_back(std::move(m)); */
    });
```

**Service / Client**：

```cpp
auto server = node->create_service<rcl_interfaces::srv::GetParameters>(
    "get_parameters", [](const rcl_interfaces::srv::GetParameters::Request& req) {
      rcl_interfaces::srv::GetParameters::Response resp;
      /* 填充 resp ... */
      return resp;                                    // 回调返回 Response
    });

auto client = node->create_client<rcl_interfaces::srv::GetParameters>("get_parameters");
client->wait_for_service();
auto resp = client->call(req);                        // 同步：需另一线程 spin
client->async_send_request(req, on_resp);             // 异步：executor 线程内回调
```

**Parameter**（远程 `ros2 param list/get/set` 直接可用）：

```cpp
node->declare_parameter("speed", int64_t{42});
node->set_parameter("speed", rcl::param::to_value(int64_t{7}));
long speed = node->get_parameter<int64_t>("speed");   // get 按目标类型转换
```

**Executor**（需要自己控制 spin 线程/多节点时，替代 `rcl::spin`）：

```cpp
rcl::Executor executor;
executor.add_node(node);
std::thread spinner([&executor]() { executor.spin(); });
// ...
executor.cancel();     // 可从任意线程调用
spinner.join();
```

**QoS 子集**（`rcl::QoS`）：reliability（reliable/best-effort）、durability
（volatile/transient-local）、history（keep-last N / keep-all）；预设值与
`rmw_qos_profile_default/sensor_data/parameters/parameter_events/services` 一致。
deadline / lifespan / liveliness 未实现。

`refuse_when_full(n)` 是 reader 侧的有界盒（keep-all + resource limits）：满了
就拒收、不 ack，配对的 `wait_for()` publisher 因此停住而不是被覆盖。只用于连续
流；一次性 latch（done / 标定 / 模型路径）必须保持 keep-last，否则后加入者拿不到
样本。**满了的 reader 最多让每次写阻塞 1 s**：rcllite 把 reliability 的
`max_blocking_time` 固定封顶 1 s（`make_dds_qos`，`src/rcllite/dds/entities.cpp`），
本地（同进程）reader 满时投递最多重试约 1 s，到点 `dds_writecdr` 失败——
`publish` **抛 `rcl::Error`**、样本不写入（不是返回 false；回调里的延迟写只在
写线程打日志）。`wait_for()` / `wait_forever()` 的 ack 流控（`dds_wait_for_acks`）
不受这个上限影响。这个上限同时保住了 teardown：重试发生在写调用内部，而写调用
握着 writer 实体，没有上限时任何在 teardown 里关 writer 的析构链（例如
GraphExecutor 因 `on_init` 抛异常而展开）都会一直等到 reader 被排空。
**teardown 仍应先丢弃 / 排空这类 reader，再关喂它的 writer**，这样收尾不必
等那 1 s。

**剩余的有界隐患（已知限制）**：在那 ≤1 s 的重试窗口内，本地投递线程同时持有
writer 实体（pin + `e->m_mutex`）与该 writer 的 `rdary_lock`，因此 teardown 关
writer / 摘除 reader 最多会被拖住约 1 s（有界，不再是死锁）。CycloneDDS 的
remote 路径每次重试都会放锁，local 路径不会——这是上游行为，rcllite 未打 patch。

**决策记录（issue #50）**：曾评估给 CycloneDDS 打 patch（让 local 失败回调像
remote 那样放锁 + 返回 `TRY_AGAIN`），隔离验证的结论是 **patch 单独不足以解除
teardown 卡死**——真正的第一道阻塞是 `dds_writecdr` 期间持有的 writer 实体锁，
teardown 卡在 `dds_delete_impl_pinned` 抢 `e->m_mutex`，根本没走到
`dds_writer_close` / `local_reader_ary_setinvalid`；而 **1 s 上限单独即可解除**。
因此**不保留 patch**（避免每次投递被拒都重启整个 fastpath 的开销与长期 patch
维护成本）。

## 行为节点类与拓扑执行（graph 模式）

需要多个节点协作、或想被 `GraphExecutor`（含 Python 侧 `pyrcllite.GraphExecutor`）
按名拉起时，把节点写成 `Node` 子类并注册到编译期注册表
（`rcllite/node_registry.hpp`，基于 vila `GlobalFactoryRegistry`）：

```cpp
class NodeB : public rcl::Node {
 public:
  NodeB(const std::string& name, const std::string& ns)
      : rcl::Node(name, ns) {
    sum_pub_ = create_publisher<rcl_interfaces::msg::Parameter>("sum");
    create_subscription<rcl_interfaces::msg::Parameter>(
        "counter", [this](const rcl_interfaces::msg::Parameter& m) {
          /* 行为：回调里可再 publish（executor 线程内，合法） */
        });
  }
 private:
  std::shared_ptr<rcl::Publisher<rcl_interfaces::msg::Parameter>> sum_pub_;
};
RCLLITE_REGISTER_NODE(NodeB);   // 注意带分号；限定名（my::NodeB）亦可
```

拓扑 JSON 用 `class` 字段实例化，配置装配叠加在构造行为之上：

```cpp
rcl::GraphExecutor executor(R"({
  "nodes": [{"name": "node_b", "class": "NodeB"}]
})");
std::thread spinner([&executor]() { executor.spin(); });
// ... executor.cancel(); spinner.join();
```

约定与边界：

- **注册宏所在库必须 `alwayslink = 1`**——注册靠 static-init，普通静态库会被
  链接器裁剪、注册静默丢失；Python FFI 场景要把插件库加进
  `//src/ffi:rcllite_ffi` 的 deps。
- `class` 声明了但未注册是**报错**（绝不静默降级成空壳）；不写 `class` 的
  节点是纯配置骨架（裸端点 + payload_hex + rate_hz，见 `graph_executor.hpp`
  头注释里的完整 schema）。
- 需要周期发布的骨架节点用配置 `rate_hz`；行为类自起线程时须在析构里 join
  （参考 `examples/graph/abc_graph.cpp` 的 NodeA）。注册表是编译期的——没有
  dlopen/运行时插件，未链接的节点以独立进程跑、线上互通。
- 完整参照：`examples/graph/abc_graph.cpp`（A 计数→B 累加→C 打印，main 自带
  流水线断言）。

## 节点生命周期钩子（on_init / on_deinit）

rcllite 自有的节点生命周期（**不是** ROS 2 managed lifecycle /
`rclcpp_lifecycle`——那套状态机仍不支持）：`GraphExecutor` 逐节点调用
`on_init`，再按 feeder-first 顺序调用 `on_deinit`。声明在 `rcllite/node.hpp`
（`on_init` / `on_deinit` / `LifecycleSink` / `mark_batch_finished` /
`request_graph_shutdown` / `wait_graph_active`）。

```cpp
class NodeB : public rcl::Node {
 public:
  NodeB(const std::string& name, const std::string& ns) : rcl::Node(name, ns) {}

  void on_init() override {   // 接端点：拓扑序，早于任何数据流动
    pub_ = create_publisher<rcl_interfaces::msg::Parameter>("sum");
    create_subscription<rcl_interfaces::msg::Parameter>(
        "counter", [this](const rcl_interfaces::msg::Parameter& m) { /* ... */ });
    worker_ = std::thread([this] { run(); });
  }

  void on_deinit() override { // 落盘 + 发最终 latch；返回即代表输出已发完
    stop_ = true;
    worker_.join();           // 安全：batch 已上报
    rcl_interfaces::msg::Parameter final_msg;
    final_msg.name = "final";
    pub_->publish(final_msg);
  }

 private:
  void run() {
    if (!wait_graph_active()) return;  // false = 图正在展开，别流
    while (!stop_) { /* ... */ }
    mark_batch_finished();             // 任意线程；它才解锁 on_deinit
  }
  std::shared_ptr<rcl::Publisher<rcl_interfaces::msg::Parameter>> pub_;
  std::thread worker_;
  std::atomic<bool> stop_{false};
};
RCLLITE_REGISTER_NODE(NodeB);
```

语义（以 `src/rcllite/graph_executor.cpp` 为准）：

- `on_init`：跑在构造 `GraphExecutor` 的线程上，每节点一次、按拓扑序；早于
  发布线程启动、也早于图被标记 active。抛异常 → **先打一条 `RCLLITE_LOGE`**、
  再放行被 park 的工作线程、取消 executor，构造函数抛 `rcl::Error`（整图展开）。
  先打日志是因为展开途中仍可能在 DDS teardown 上等（每个卡住的写最多 1 s，见
  下面线程模型里的 `refuse_when_full` 一条），日志是原始错误最可靠的痕迹。
- `on_deinit`：跑在独立线程上（**不是** spin 线程，spin 仍在派发回调，故要与
  在途回调并发对待）；抛异常只打日志，该节点仍算完成、图继续收尾。
- 两个钩子默认空实现。从不调 `mark_batch_finished()` 的节点永不收尾，它的下游
  也一样。
- **结束顺序（feeder-first）**：只有拓扑 `class` 节点参与；`b` feeds `c` = `c`
  订阅了 `b` 发布的 topic，依据是节点用 `create_publisher` /
  `create_subscription` 声明的端点（不靠发现；配置驱动的裸端点、管线 topic
  `/parameter_events`·`/ros_discovery_info`·`/rosout`、自环都不算，且图在构造
  结束时固定）。`on_deinit` 启动条件 = 自身（及其环内成员）已上报 batch **且**
  全部 feeder 的 `on_deinit` 已返回 → 上报顺序无关，收尾时订阅已握着 feeder 的
  最终样本。成环接线按 Tarjan SCC 塌缩为一个单元：成员一起 deinit，且全部成员
  完成才算该单元完成。拓扑级 `"deinit_drain"`（秒，默认 `0.3`）在每次
  `on_deinit` 前先睡，让在途样本落地。
- 调度 pass 跑在 spin 线程（guard 触发的 waitable，无私有调度线程）；
  `set_on_finished` 在全部 class 节点的 `on_deinit` 返回后触发一次，
  `finished()` 是同一状态的权威查询。
- 配套 API：`wait_graph_active()`（park 到全部 `on_init` 跑完；`false` = 图
  正在展开，直接退出）、`mark_batch_finished()`（任意线程，重复上报被忽略）、
  `request_graph_shutdown()`（只通知宿主 `set_on_shutdown`，宿主仍需自己
  `cancel()`）。没装 `LifecycleSink`（`GraphExecutor` 之外的独立节点）时分别
  退化为打日志的空操作 / 立即 `true` / 空操作。
- 测试参照：`tests/graph_executor_test.cpp` 的 lifecycle 组
  （`DeinitRunsFeederFirstRegardlessOfReportOrder`、
  `CyclicWiringCollapsesIntoOneUnit`、`OnInitThrowUnwindsTheGraph` 等）。

## 线程模型（写代码必须遵守）

- `Publisher::publish`、`Client::async_send_request`：任意线程。
- 阻塞变体 `publish(msg, timeout)`、`wait_for_subscribers` 会停住调用线程，
  不要在 executor 回调里调用（除非有意卡住 spin 线程）。
- 回调（订阅、服务、参数服务）：统一在 `Executor::spin` 线程内派发；
  **单 executor 内回调串行，无需加锁**。
- 回调里 `publish` / `async_send_request` **不在 spin 线程写**：载荷拷贝进
  executor 缓冲池后排入每 Executor 一个的 FIFO 写线程，入队即返回 true、
  不阻塞 spin 线程（回调不会与只有 spin 线程能排空的有界 reader 互等）；
  入队后的失败/超时只在写线程打日志（回调拿不到），QoS wait 背压作用在
  写线程上。
- 服务应答走 `write_direct`，仍在 spin 线程同步写。
- `~Executor` 不派发回调：只丢弃 reader 收到的样本，直到挂起写排空后 join
  写线程（挂起写会被写完，不是丢弃；但 teardown 会等到写线程空闲）。
- 析构顺序上 writer 先于 reader 消失：`GraphExecutor` 的 `nodes` 向量（裸
  publisher 持有 `dds::Writer`）在 `Executor`（持有节点、节点持有订阅）之前
  析构，所以 **reader 的 `discard()`/删除一定晚于 writer 的 `dds_delete`**。
  还有 `refuse_when_full` reader 满着时，同进程 reliable writer 的删除要等在途
  写返回（写调用握着 writer 实体，见上面 QoS 一节）——上限 1 s，析构链不会永久
  停住；teardown 先自己丢弃 / 排空这类 reader 就连这 1 s 也不用等。注意这
  ≤1 s 的重试窗口里，在途写同时钉住该 writer 的 `rdary_lock`（上游 local 路径
  的行为，rcllite 未打 patch），所以关 writer / 摘除 reader 最多被拖住约 1 s
  ——有界等待，不是死锁。
- 订阅回调：`const T&` 的引用只在回调期间有效，要留存就拷贝，或改用
  `std::shared_ptr<const T>` 回调（留存只加引用计数）。`const T&` 回调的样本
  反序列化进订阅复用的 scratch，手写消息类型的 `deserialize` 必须给每个字段
  赋值（生成代码满足）。
- 同步 `Client::call` 需要 executor 在另一线程 spin，否则死等。
- `spin` / `spin_once` 不可在持有回调内锁的情况下调用。

## BUILD 目标

可执行文件用 `build_defs.bzl` 的 `rcllite_cc_binary`（自动带平台编译参数），
依赖消息库与核心库：

```python
load("//:build_defs.bzl", "rcllite_cc_binary")

rcllite_cc_binary(
    name="rcllite_my_node",
    srcs=["my_node.cpp"],
    deps=[
        "//msg:rcl_interfaces",  # 用到的消息包
        "//src/rcllite",
    ],
)
```

示例统一加进 `examples/BUILD.bazel` 的 `RCLLITE_EXAMPLES` 列表即可
（名字约定 `rcllite_<example>`）；图/拓扑类示例放独立的 `examples/graph/`
子包（见 `examples/graph/BUILD.bazel`）。

## 验证

```bash
bazelisk build //examples:rcllite_my_node
bazelisk run //examples:rcllite_my_node
```

与 ROS 2 互通联调（需真实网络；Windows 宿主 ↔ Docker NAT 下 UDP 不通，
两侧都要在容器/同一网络内，ROS 2 侧 `export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp`）：

```bash
ros2 topic echo /chatter          # 收 rcllite talker 的消息
ros2 topic pub /chatter ...       # 发给 rcllite listener
ros2 node list                    # 应看到 rcllite 节点名
```

新功能（非示例）还需在 `tests/` 加单元测试：dep 用
`//src/rcllite:rcllite_under_test` + `//tests/mock:mock_ddsc`，
照 `tests/client_test.cpp` 的既有模式写。
