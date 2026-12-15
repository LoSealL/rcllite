// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
//
// Manual regression guard for buffer reuse (real CycloneDDS, loopback):
// once a stream of multi-megabyte samples is warm, publishing and
// dispatching it must not pay the first-touch page faults of fresh buffers.
// Tagged "manual" because it reads process-wide counters.
#if defined(_WIN32)
// clang-format off
// windows.h comes first: psapi.h needs its types, and it must not drag in
// winsock.h ahead of the winsock2.h the DDS headers include.
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <psapi.h>
// clang-format on
#else
#include <sys/resource.h>
#endif

#include <gtest/gtest.h>

#include <chrono>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <memory>
#include <utility>
#include <vector>

#include "rcllite/rcllite.hpp"
#include "rcllite_types/rcl_interfaces/parameter.hpp"

namespace {

using rcl_interfaces::msg::Parameter;

constexpr size_t kPayloadBytes = 1920 * 1200 * 3;  // one uncompressed RGB frame
constexpr int kWarmup = 12;
constexpr int kSamples = 50;
// Pages one fresh buffer of the payload size first-touches.
constexpr double kPagesPerBuffer = static_cast<double>(kPayloadBytes) / 4096.0;

uint64_t minor_faults() {
#if defined(_WIN32)
  PROCESS_MEMORY_COUNTERS counters{};
  GetProcessMemoryInfo(GetCurrentProcess(), &counters, sizeof(counters));
  return counters.PageFaultCount;
#else
  struct rusage usage{};
  getrusage(RUSAGE_SELF, &usage);
  return static_cast<uint64_t>(usage.ru_minflt);
#endif
}

Parameter make_frame() {
  Parameter m;
  m.name = "frame";
  m.value.type = 9;  // PARAMETER_BYTE_ARRAY
  m.value.byte_array_value.assign(kPayloadBytes, 0x5A);
  return m;
}

class BufferReuseTest : public ::testing::Test {
 protected:
  void SetUp() override {
    // One node with both endpoints on one topic: CycloneDDS delivers
    // locally, so the counters only see rcllite's own buffers.
    node_ = std::make_shared<rcl::Node>("buffer_reuse");
    executor_.add_node(node_);
    pub_ = node_->create_publisher<Parameter>("frames", rcl::QoS().keep_last(1));
    frame_ = make_frame();
  }

  struct Result {
    uint64_t faults;
    double ms_per_sample;
  };

  /// Publish `kSamples` frames after a warm-up; report the page faults and
  /// the time the steady stream cost.
  Result stream() {
    for (int i = 0; i < kWarmup; ++i) {
      pub_->publish(frame_);
      executor_.spin_some();
    }
    const uint64_t before = minor_faults();
    const auto start = std::chrono::steady_clock::now();
    for (int i = 0; i < kSamples; ++i) {
      pub_->publish(frame_);
      executor_.spin_some();
    }
    const double ms = std::chrono::duration<double, std::milli>(
                          std::chrono::steady_clock::now() - start)
                          .count();
    return Result{minor_faults() - before, ms / kSamples};
  }

  rcl::Executor executor_;
  std::shared_ptr<rcl::Node> node_;
  std::shared_ptr<rcl::Publisher<Parameter>> pub_;
  Parameter frame_;
};

TEST_F(BufferReuseTest, FreshBufferReference) {
  // What one buffer costs when it is not reused: a fresh allocation touched
  // for the first time.  Printed for comparison, not asserted — allocators
  // differ in how eagerly they hand the same pages back.
  uint64_t sink = 0;
  const uint64_t before = minor_faults();
  for (int i = 0; i < kSamples; ++i) {
    std::vector<uint8_t> fresh(kPayloadBytes);
    fresh[kPayloadBytes / 2] = 0x5A;
    sink += fresh[kPayloadBytes / 2];
  }
  const double faults = static_cast<double>(minor_faults() - before) / kSamples;
  std::printf("reference: fresh %.1f MiB buffer per sample: %.0f faults/sample\n",
              static_cast<double>(kPayloadBytes) / 1048576.0, faults);
  EXPECT_GT(sink, 0u);  // keeps the loop from being optimized away
}

TEST_F(BufferReuseTest, BorrowedCallbackStopsFaulting) {
  size_t received = 0;
  node_->create_subscription<Parameter>(
      "frames",
      [&](const Parameter& m) { received += m.value.byte_array_value.size(); },
      rcl::QoS().keep_last(1));

  const Result result = stream();
  std::printf("borrowed callback: %.0f faults/sample, %.2f ms/sample\n",
              static_cast<double>(result.faults) / kSamples, result.ms_per_sample);
  EXPECT_EQ(received, static_cast<size_t>(kWarmup + kSamples) * kPayloadBytes);
  // A stream without reuse first-touches three buffers per sample (writer,
  // serdata, scratch); a quarter of one buffer's worth means reuse is broken.
  EXPECT_LT(static_cast<double>(result.faults) / kSamples, kPagesPerBuffer * 0.25);
}

TEST_F(BufferReuseTest, OwnedCallbackStopsFaulting) {
  std::deque<std::shared_ptr<const Parameter>> queue;  // a worker's intake
  node_->create_subscription<Parameter>(
      "frames",
      [&](std::shared_ptr<const Parameter> m) {
        queue.push_back(std::move(m));
        if (queue.size() > 4) {
          queue.pop_front();
        }
      },
      rcl::QoS().keep_last(1));

  const Result result = stream();
  std::printf("owned callback: %.0f faults/sample, %.2f ms/sample\n",
              static_cast<double>(result.faults) / kSamples, result.ms_per_sample);
  EXPECT_EQ(queue.size(), 4u);
  EXPECT_LT(static_cast<double>(result.faults) / kSamples, kPagesPerBuffer * 0.25);
}

}  // namespace
