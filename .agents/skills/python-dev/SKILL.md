---
name: python-dev
description: rcllite 的 Python 侧开发：pyrcllite 绑定的构建、FFI 库加载机制、Node/GraphMonitor/GraphExecutor API、节点类注册表、生成的消息编解码（_types.py）与漂移校验、新增 FFI 函数的流程、lint 三件套与 pytest。当需要开发/调试 Python 绑定、扩展 FFI 接口、给 pyrcllite 增删消息类型、排查 rcllite_ffi 库加载失败时使用。
---

# Python 侧开发（pyrcllite）

## 架构

```
python/pyrcllite/          纯 Python 包（定位 3.12）
  _ffi.py                  FFI 库定位与加载（cache 单例）
  node.py                  Node 包装（句柄 + 专属 Executor + pub/sub + init_dds）
  qos.py                   QoS（depth / reliable / transient_local）
  _cdr.py                  CDR 引擎（CdrWriter / CdrReader / Message 基类）；
                           _put/_get 按 __wire__ 走线，线规则只在这里
  _types.py                生成的消息声明：tools/msg_codegen.py 从上游 .msg 生成
                           字段 + __wire__（.msg 各行原文），与 C++ rcllite_types
                           同源（随包提交，勿手改）
  messages.py              消息类型的对外入口：重导出 _types.py + 早期手写编解码
  pubsub.py                Publisher / Subscription 薄包装 + 回调 trampoline
  graph.py                 GraphMonitor（快照 / digraph / save）
  executor.py              GraphExecutor（拓扑 → 单进程拉起）+ registered_node_classes()
  __main__.py              独立抓图 CLI：python -m pyrcllite
src/ffi/rcllite_ffi.cpp    C++ 胶水（TVM FFI，TVM_FFI_DLL_EXPORT_TYPED_FUNC）
                           //src/ffi:rcllite_ffi_lib 编译为共享库（linkshared），
                           //src/ffi:rcllite_ffi（别名 bundle）落盘为规范文件名
                           并拷到 python/pyrcllite/_native/
apache-tvm-ffi (pip)       FFI 运行时（复用 vila 的机制；Bazel 侧经
                           vila 的 tvm_ffi_extension 从 pip 包发现头与 libtvm_ffi）
```

C++ 对象一律用 int64 handle 寻址（进程级 registry，handle 不复用，0 恒无效）；
Python 侧只做薄包装（类型注解 + docstring）。FFI 导出分四组：
`node_*`（生命周期 + spin/cancel）、`init_dds + pub_* / sub_*`（DDS 预配置 +
类型无关 CDR pub/sub：create/publish/destroy，订阅回调以
`TypedFunction<void(Bytes)>` 跨 FFI，在 spin 线程派发）、`graph_*`
（嗅探 start/stop/snapshot）、`graph_exec_*`（拓扑 create/spin/spin_once/
cancel/status/destroy/registered_nodes）。C++ 侧类型名走
`rcl::dds_type_name`（"pkg/msg/Name" → DDS 全名，非法即抛错）。

## 构建与安装

```bash
pip install apache-tvm-ffi             # FFI 运行时（Bazel 构建也依赖它，先装）
bazelisk build //src/ffi:bundle        # 产物拷到 python/pyrcllite/_native/
pip install -e ".[test,graph,launch]"  # graph=networkx（GraphML/GEXF/DOT），
                                       # launch=PyYAML（YAML 拓扑）
```

## 共享库查找顺序（`pyrcllite/_ffi.py`）

1. `$RCLLITE_FFI_LIB` —— 显式指定共享库路径（CI/部署用）
2. `python/pyrcllite/_native/` —— `//src/ffi:bundle` 的落盘位置，也是平台
   wheel 内置库的位置；仓库内开发默认命中
3. 当前工作目录

不探测 bazel-bin / bazel-out 等编译输出目录——那是开发环境布局，客户环境
里只有 wheel 内置的 `_native/`。Windows 下加载前会把库所在目录注册为 DLL
搜索目录，以便解析同级运行时 DLL（tvm_ffi）。加载失败的报错会列出全部尝试
路径——排查时先确认 `bazelisk build //src/ffi:rcllite_ffi` 是否成功、再看路径
列表。genrule 的声明输出是 bazel-out 里的 `rcllite_ffi.dll` /
`librcllite_ffi.so`（拷入 `_native/` 是动作副产物）：手动删掉 `_native/`
后 Bazel 仍报 up-to-date，需删该输出再 build 才会重拷。

## 四块能力

### 1. 节点初始化与执行（`node.py`）

```python
import pyrcllite

node = pyrcllite.Node("talker")  # 创建即对 ros2 node list 可见
node.name
node.namespace
node.fully_qualified_name
node.spin_once(100)  # 等待最多 100ms 处理一批事件；timeout_ms=None 无限等
node.spin()
node.cancel()  # 阻塞 spin + 任意线程 cancel
node.destroy()  # 幂等；或用 with 语句
```

后台 spin 模式见 `python/examples/bring_up_node.py`（threading + spin_once 循环）。

### 1b. 类型化 pub/sub（`qos.py` + `messages.py` + `pubsub.py`）

```python
import pyrcllite

pyrcllite.init_dds(7606, ["127.0.0.1:7601"])  # 可选：全 TCP 拓扑，须在首个 Node 前
node = pyrcllite.Node("recon")
pub = node.create_publisher(pyrcllite.String, "/map", pyrcllite.QoS.latched())
sub = node.create_subscription(pyrcllite.Image, "/img", on_img, pyrcllite.QoS(30))
pub.publish(pyrcllite.String(data="out/map.ply"))
```

自带编解码：Empty/String/PoseStamped/TransformStamped/Image/CameraInfo
（`messages.py` 手写）、CompressedImage/PointCloud2/PointField/
OccupancyGrid/MapMetaData 及其嵌套的 Time/Header/Point/Quaternion/Pose
（`_types.py` 生成）。线格式均与 C++ 逐字节一致，pytest golden
锁定。**新增类型不要再手抄**：把该 `.msg`（连同它嵌套的类型）列进
`//python/pyrcllite:types_sources`（上游仓库未 pin 的先在 `MODULE.bazel`
加 `iface_git`），然后

```bash
bazelisk run //tests:py_types_update     # 重新生成 _types.py
bazelisk test //tests:py_types_up_to_date  # 漂移校验（含在 //tests/... 里）
```

生成的类都是 `Message` 子类、自动进 `WIRE_TYPES`；要在包顶层可见就把它加进
`messages.py` 的 `__all__` 与 `pyrcllite/__init__.py` 的重导出。非自带类型在
create_* 即 TypeError（不静默失配）。回调在 spin 线程派发（FFI 已放 GIL），
publish 任意线程可调；**端点由 node 持有**（rclpy 语义，`_endpoints` 存强引用）：
丢弃 `create_*` 返回值安全，端点存活到 `node.destroy()` 或其显式 `destroy()`。
全量演示 `python/examples/pub_sub.py`（回环 + latch + TCP）。

### 2. 运行图嗅探（`graph.py`，C++ 侧 `src/rcllite/graph.hpp`）

```python
with pyrcllite.GraphMonitor() as m:
    time.sleep(3)  # 等发现收敛
    snap = m.snapshot()  # dict: nodes/topics/services/edges/endpoints/logs
    m.save("graph.json")  # 原始数据
    m.save("graph.graphml", fmt="graphml")  # networkx DiGraph（需 graph extra）
```

独立抓图（不依赖任何节点代码）：`python -m pyrcllite --wait 5 -o graph.json
--logs 20`。信息源三路融合：DDS 内建 topic（端点真相，含 rcllite 自身）、
`ros_discovery_info`（节点命名，权威）、`rt/rosout`（日志环形缓冲，仅 ROS 2
对端发布）。edges 为有向数据流（pub→sub、client→server），管道 topic
（ros_discovery_info / rt/rosout / rt/parameter_events）保留在原始数据但不进 edges。

### 3. 拓扑执行（`executor.py`，C++ 侧 `src/rcllite/graph_executor.hpp`）

```python
with pyrcllite.GraphExecutor("topology.yaml") as e:  # 也接受 .json/文本/dict
    e.spin_once(100)
    e.status()  # 每端点 published/received 计数
```

节点 schema：`name`（必需）、`namespace`、`class`（已注册行为类，见下）、
`parameters`（bool/int/float/str）、`publishers`（`topic`/`type`/`payload_hex`
原始 CDR 含封装头/`rate_hz`/`qos`）、`subscriptions`（计数不反序列化）。
类型名接受 `pkg/msg/Name` 或完整 DDS 名；相对 topic 按 namespace 展开。
完整示例：`python/examples/topology.yaml` + `run_topology.py`。

### 4. 行为节点类注册表（`src/rcllite/node_registry.hpp`）

带行为的节点写成 `Node` 子类并注册，拓扑 `class` 字段按名实例化：

```cpp
class MyTalker : public rcl::Node {
 public:
  MyTalker(const std::string& name, const std::string& ns)
      : rcl::Node(name, ns) { /* 类型化 pub/sub、回调 */ }
};
RCLLITE_REGISTER_NODE(my::MyTalker);
```

构造行为先跑，配置装配叠加其上；class 未注册是**报错**（不静默降级）。
Python 查询可用类：`pyrcllite.registered_node_classes()`。端到端参照：
`examples/graph/abc_graph.cpp`（A 计数→B 累加→C 打印）。

## 新增一个 FFI 函数

1. `src/ffi/rcllite_ffi.cpp`：实现函数，用 `TVM_FFI_DLL_EXPORT_TYPED_FUNC`
   导出。约定：引用已有 `lookup(handle)` 辅助；抛错用
   `TVM_FFI_THROW(ValueError)`。typed 函数支持 void/bool/int64/double/string。
2. 若返回/持有 C++ 对象，进 registry（`g_*_mtx` + map），Python 侧只拿
   int64 handle；析构要能安全处理并发 spin（参考 `node_destroy`——先 cancel
   再释放）。阻塞调用（spin 等）无需特殊处理：TVM FFI 默认释放 GIL。
3. `python/pyrcllite/` 加薄包装（类型注解 + docstring，参考 `node.py`）。
4. 重建：`bazelisk build //src/ffi:bundle`（`.py` 改动无需重建）。

## Lint 与测试（提交前三件套全绿）

配置全在根 `pyproject.toml`，Python 定位 3.12：

```bash
ruff check python && ruff format --check python   # preview 开启、行宽 88
python -m pyright                                 # include = python/
python -m pylint python                           # 10.00/10
pip install -e ".[test]" && pytest                # testpaths = python/tests
```

注意：有意的宽泛 except / 惰性 import 用内联 `# pylint: disable=...` 注明理由；
`__init__.py` 只放 docstring 与 re-export（ruff preview 的 non-empty-init-module）。

## 验证

```bash
bazelisk build //src/ffi:bundle      # C++ 胶水改动后必须重建（拷入 _native/）
python python/examples/bring_up_node.py 10     # 冒烟：ros2 node list 显示 /py_bringup
python python/examples/run_topology.py python/examples/topology.yaml 5
python -m pyrcllite --wait 5 -o graph.json     # 抓图（可对照上方两个进程）
bazelisk run //examples/graph:abc_graph        # C++ 侧行为节点流水线（自带断言）
```

C++ 侧单测在 `tests/graph_executor_test.cpp`（mock ddsc）。跨机/容器互通注意
事项同 C++（见 write-node skill）。
