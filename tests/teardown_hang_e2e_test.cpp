// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
//
// Manual end-to-end reproduction for issue #50: an `on_init` failure must not
// park the GraphExecutor teardown.  Real CycloneDDS on the loopback path --
// it binds real sockets, so it carries the "manual" tag:
//
//   bazelisk test //tests:teardown_hang_e2e_test --test_output=all
//
// Shape of the repro (one process, all endpoints local):
//
//   * "feeder" publishes a reliable transient-local latch from a detached
//     thread, forever;
//   * "consumer" subscribes to it with `refuse_when_full(1)` and is never
//     drained (nothing spins before on_init throws), so it fills after one
//     sample;
//   * "boom" sleeps, then throws from on_init.
//
// The feeder's next local delivery is rejected, and CycloneDDS retries it
// inside `dds_writecdr` -- a call that holds the writer entity, so closing
// that writer (and with it the whole destructor chain) waits for the write to
// return.  With an unbounded reliability max_blocking_time the write never
// returns; rcllite caps it at 1 s (`src/rcllite/dds/entities.cpp`), so the
// write gives up, `publish` fails and teardown completes.
// That retry still holds the writer's `rdary_lock` for the whole window
// (upstream behaviour; rcllite carries no patch for it), so closing a writer
// or removing a reader can stall for up to that second -- bounded, not a
// deadlock.
//
// Two tests, in this order:
//
//   1. `DrainingTheReaderFirstUnblocksTheWriterClose` -- draining the bounded
//      reader first releases the in-flight write, so the same writer close
//      returns in milliseconds.
//   2. `OnInitFailureTeardownReturns` -- the repro.  It asserts teardown
//      RETURNS within 30 s after on_init threw.  Before the cap it never did,
//      and the process could not unwind at all (the stuck writer deletion is
//      what an orderly exit would need too), so the test reports on stderr and
//      hard-exits instead of hanging the bazel test run.
//
// Control: swapping `refuse_when_full(1)` for `keep_last(1)` in FullConsumer
// makes test 2 pass in ~2 s, so the hang is caused by the full reader and
// nothing else in the topology.
#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <stdexcept>
#include <string>
#include <thread>

#include "rcllite/graph_executor.hpp"
#include "rcllite/node_registry.hpp"
#include "rcllite/rcllite.hpp"
#include "rcllite_types/rcl_interfaces/parameter.hpp"

namespace {

using namespace std::chrono_literals;
using rcl_interfaces::msg::Parameter;

/// A reliable transient-local latch, published forever from a detached thread
/// (nothing joins it, so teardown reaches the writer close).
class EndlessFeeder : public rcl::Node {
 public:
  EndlessFeeder(const std::string& name, const std::string& ns) : rcl::Node(name, ns) {}

  ~EndlessFeeder() {
    // Only reached when teardown gets this far: stop the publisher before the
    // writer goes away.  A write that never returns (the issue #50 case) never
    // gets here.
    stop_.store(true);
    std::this_thread::sleep_for(100ms);
  }

  void on_init() override {
    pub_ = create_publisher<Parameter>("calib",
                                       rcl::QoS().set_transient_local().keep_last(10));
    std::thread([this] {
      Parameter m;
      m.name = "calib";
      while (!stop_.load()) {
        try {
          pub_->publish(m);
        } catch (const rcl::Error&) {
          // The bounded reader is full and the write gave up after the 1 s
          // max_blocking_time cap -- exactly what keeps teardown unblocked.
        }
        std::this_thread::sleep_for(5ms);
      }
    }).detach();
  }

 private:
  std::shared_ptr<rcl::Publisher<Parameter>> pub_;
  std::atomic<bool> stop_{false};
};

RCLLITE_REGISTER_NODE(EndlessFeeder);

/// Never drained: full after one sample, so every later delivery is rejected.
class FullConsumer : public rcl::Node {
 public:
  FullConsumer(const std::string& name, const std::string& ns) : rcl::Node(name, ns) {}

  void on_init() override {
    create_subscription<Parameter>(
        "calib", [](const Parameter&) {}, rcl::QoS().refuse_when_full(1));
  }
};

RCLLITE_REGISTER_NODE(FullConsumer);

/// Waits for the consumer to fill up, then fails the graph.
class LateThrower : public rcl::Node {
 public:
  LateThrower(const std::string& name, const std::string& ns) : rcl::Node(name, ns) {}

  void on_init() override {
    std::this_thread::sleep_for(2s);
    throw std::runtime_error("boom");
  }
};

RCLLITE_REGISTER_NODE(LateThrower);

/// The remedy checked without touching rcllite's teardown: drain the bounded
/// reader FIRST, and the write that would otherwise retry until the
/// max_blocking_time cap returns as soon as there is room again.
TEST(TeardownE2E, DrainingTheReaderFirstUnblocksTheWriterClose) {
  auto node_pub = std::make_shared<rcl::Node>("drain_pub");
  auto node_sub = std::make_shared<rcl::Node>("drain_sub");
  node_sub->create_subscription<Parameter>(
      "drain", [](const Parameter&) {}, rcl::QoS().refuse_when_full(1));
  auto pub = node_pub->create_publisher<Parameter>("drain", rcl::QoS().keep_last(2));
  ASSERT_TRUE(pub->wait_for_subscribers(10s));

  Parameter m;
  m.name = "frame";
  ASSERT_TRUE(pub->publish(m));  // fills the reader

  // Retries inside dds_write until the reader has room again (or the cap hits,
  // in which case publish throws -- a clean failure, not a stall).
  std::atomic<bool> written{false};
  std::thread second([&] {
    try {
      written.store(pub->publish(m));
    } catch (const rcl::Error&) {
      written.store(false);
    }
  });

  rcl::Executor exec;
  exec.add_node(node_sub);
  std::thread spinner([&exec] { exec.spin(); });
  for (int i = 0; i < 300 && !written.load(); ++i) {
    std::this_thread::sleep_for(10ms);
  }
  EXPECT_TRUE(written.load()) << "draining did not release the parked write";
  exec.cancel();
  spinner.join();
  second.join();

  // No full reader left: closing the writer must return.
  std::atomic<bool> closed{false};
  std::thread closer([&] {
    pub.reset();
    node_pub.reset();
    closed.store(true);
  });
  const auto deadline = std::chrono::steady_clock::now() + 15s;
  while (!closed.load() && std::chrono::steady_clock::now() < deadline) {
    std::this_thread::sleep_for(20ms);
  }
  if (!closed.load()) {
    std::fprintf(stderr,
                 "WRITER CLOSE HANG: draining the reader first did not unblock "
                 "the writer deletion; exiting hard.\n");
    std::fflush(nullptr);
    std::_Exit(1);
  }
  closer.join();
}

TEST(TeardownE2E, OnInitFailureTeardownReturns) {
  static const char* kTopology = R"({
    "deinit_drain": 0.0,
    "nodes": [
      {"name": "feeder", "class": "EndlessFeeder"},
      {"name": "consumer", "class": "FullConsumer"},
      {"name": "boom", "class": "LateThrower"}
    ]
  })";

  std::atomic<bool> done{false};
  std::atomic<bool> threw{false};
  std::thread worker([&] {
    try {
      rcl::GraphExecutor exec(kTopology);
    } catch (const rcl::Error&) {
      threw.store(true);
    }
    done.store(true);
  });

  // on_init itself needs ~2 s (LateThrower) plus discovery; teardown after the
  // throw must then return promptly.
  const auto deadline = std::chrono::steady_clock::now() + 30s;
  while (!done.load() && std::chrono::steady_clock::now() < deadline) {
    std::this_thread::sleep_for(50ms);
  }

  if (!done.load()) {
    std::fprintf(stderr,
                 "TEARDOWN HANG (issue #50): the GraphExecutor did not finish "
                 "tearing down within 30 s after on_init threw, while a "
                 "refuse_when_full reader was full.  The writer deletion is "
                 "stuck, so the process cannot unwind; exiting hard.\n");
    std::fflush(nullptr);
    std::_Exit(1);
  }

  worker.join();
  EXPECT_TRUE(threw.load()) << "on_init should have thrown";
}

}  // namespace
