// Unit tests for the subscription delivery paths against the mock ddsc:
// scratch reuse for const& callbacks (field-exact reuse, re-entrancy,
// malformed samples) and message ownership for shared_ptr callbacks
// (retention across samples, recycling, release on other threads).
// No network, fully deterministic.
#include <gtest/gtest.h>

#include <atomic>
#include <cstdint>
#include <memory>
#include <string>
#include <thread>
#include <utility>
#include <vector>

#include "mock/mock_ddsc.h"
#include "rcllite/rcllite.hpp"
#include "rcllite_types/rcl_interfaces/parameter.hpp"
#include "rcllite_types/rcl_interfaces/parameter_event.hpp"

namespace {

using rcl_interfaces::msg::Parameter;
using rcl_interfaces::msg::ParameterEvent;

template <typename T>
std::vector<uint8_t> serialize(const T& msg) {
  rcl::CdrWriter w;
  T::serialize(msg, w);
  return w.payload();
}

Parameter make_parameter(const std::string& name, size_t bytes) {
  Parameter p;
  p.name = name;
  p.value.type = 9;  // PARAMETER_BYTE_ARRAY
  p.value.byte_array_value.assign(bytes, static_cast<uint8_t>(name.size()));
  p.value.bool_array_value = {true, false, true};
  p.value.integer_array_value = {1, -2, 3};
  p.value.double_array_value = {0.5, -1.5};
  p.value.string_array_value = {name, name + "!"};
  return p;
}

ParameterEvent make_event(size_t parameters, size_t bytes) {
  ParameterEvent e;
  for (size_t i = 0; i < parameters; ++i) {
    e.new_parameters.push_back(make_parameter("p" + std::to_string(i), bytes));
  }
  e.deleted_parameters.push_back(make_parameter("gone", 8));
  e.changed_parameters.push_back(make_parameter("changed", 0));
  return e;
}

/// Hand-written message type (what a user would write by hand) that counts
/// its live instances, so a leaked or double-freed pooled message shows.
struct Counted {
  using M = Counted;

  std::vector<uint8_t> data;
  static inline std::atomic<int> alive{0};

  Counted() { alive.fetch_add(1); }
  ~Counted() { alive.fetch_sub(1); }

  static void serialize(const M& msg, rcl::CdrWriter& w) {
    w.align_to(4);
    w.write_uint32(static_cast<uint32_t>(msg.data.size()));
    if (!msg.data.empty()) {
      w.write_aligned(msg.data.data(), msg.data.size(), 1);
    }
  }

  static bool deserialize(M& msg, rcl::CdrReader& r) {
    r.align_to(4);
    const uint32_t n = r.read_uint32();
    if (n > r.remaining()) {
      return false;
    }
    msg.data.resize(n);
    if (n != 0) {
      r.align_to(1);
      r.read_bytes(msg.data.data(), n);
    }
    return true;
  }
};

class SubscriptionTest : public ::testing::Test {
 protected:
  void SetUp() override { mock_dds::reset(); }
  void TearDown() override { Counted::alive.store(0); }
};

TEST_F(SubscriptionTest, ScratchIsReusedAcrossSamples) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<const Parameter*> seen;
  auto sub = node->create_subscription<Parameter>(
      "parameters", [&](const Parameter& m) { seen.push_back(&m); });
  const dds_entity_t reader = mock_dds::last_reader();

  const auto first = serialize(make_parameter("first", 4096));
  const auto second = serialize(make_parameter("second", 1024));
  mock_dds::enqueue_sample(reader, first.data(), first.size());
  mock_dds::enqueue_sample(reader, second.data(), second.size());
  sub->dispatch();

  ASSERT_EQ(seen.size(), 2u);
  EXPECT_EQ(seen[0], seen[1]);  // one scratch, not one message per sample
}

TEST_F(SubscriptionTest, ReusedScratchMatchesFreshDeserialize) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<ParameterEvent> seen;
  auto sub = node->create_subscription<ParameterEvent>(
      "events", [&](const ParameterEvent& m) { seen.push_back(m); });
  const dds_entity_t reader = mock_dds::last_reader();

  // A long sample, then a short one: the short one must not inherit a single
  // element of the long one, in any sequence, at any nesting depth.
  const auto big = serialize(make_event(3, 2048));
  const auto small = serialize(make_event(1, 0));
  mock_dds::enqueue_sample(reader, big.data(), big.size());
  mock_dds::enqueue_sample(reader, small.data(), small.size());
  sub->dispatch();

  ASSERT_EQ(seen.size(), 2u);
  EXPECT_EQ(serialize(seen[0]), big);
  EXPECT_EQ(serialize(seen[1]), small);  // byte-exact == every field equals a
                                         // fresh deserialize of `small`
  ASSERT_EQ(seen[1].new_parameters.size(), 1u);
  EXPECT_TRUE(seen[1].new_parameters[0].value.byte_array_value.empty());
}

TEST_F(SubscriptionTest, MalformedSampleIsDroppedAndScratchRecovers) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<Parameter> seen;
  auto sub = node->create_subscription<Parameter>(
      "parameters", [&](const Parameter& m) { seen.push_back(m); });
  const dds_entity_t reader = mock_dds::last_reader();

  // Valid encapsulation header, a string length of 5 and nothing behind it.
  const std::vector<uint8_t> truncated = {0x00, 0x01, 0x00, 0x00, 0x05, 0x00};
  const auto good = serialize(make_parameter("good", 64));
  mock_dds::enqueue_sample(reader, truncated.data(), truncated.size());
  mock_dds::enqueue_sample(reader, good.data(), good.size());
  sub->dispatch();

  ASSERT_EQ(seen.size(), 1u);
  EXPECT_EQ(serialize(seen[0]), good);
}

TEST_F(SubscriptionTest, ReentrantDispatchKeepsOuterMessageIntact) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<const Parameter*> seen;
  Parameter outer_after;
  dds_entity_t reader = DDS_RETCODE_ERROR;
  std::shared_ptr<rcl::Subscription<Parameter>> sub;
  sub = node->create_subscription<Parameter>("parameters", [&](const Parameter& m) {
    seen.push_back(&m);
    if (seen.size() == 1) {
      // The callback re-enters this subscription while it still uses `m`.
      const auto nested = serialize(make_parameter("nested", 128));
      mock_dds::enqueue_sample(reader, nested.data(), nested.size());
      sub->dispatch();
      outer_after = m;
    }
  });
  reader = mock_dds::last_reader();

  const auto outer = serialize(make_parameter("outer", 256));
  mock_dds::enqueue_sample(reader, outer.data(), outer.size());
  sub->dispatch();

  ASSERT_EQ(seen.size(), 2u);
  EXPECT_NE(seen[0], seen[1]);  // the nested sample got a message of its own
  EXPECT_EQ(serialize(outer_after), outer);
}

TEST_F(SubscriptionTest, GenericLambdaCallbackBorrows) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<std::string> names;
  auto sub = node->create_subscription<Parameter>(
      "parameters", [&](const auto& m) { names.push_back(m.name); });
  const dds_entity_t reader = mock_dds::last_reader();

  const auto sample = serialize(make_parameter("borrowed", 0));
  mock_dds::enqueue_sample(reader, sample.data(), sample.size());
  sub->dispatch();

  ASSERT_EQ(names.size(), 1u);
  EXPECT_EQ(names[0], "borrowed");
}

TEST_F(SubscriptionTest, OwnershipCallbackKeepsMessagesAlive) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<std::shared_ptr<const ParameterEvent>> kept;
  auto sub = node->create_subscription<ParameterEvent>(
      "events",
      [&](std::shared_ptr<const ParameterEvent> m) { kept.push_back(std::move(m)); });
  const dds_entity_t reader = mock_dds::last_reader();

  const auto first = serialize(make_event(2, 512));
  const auto second = serialize(make_event(1, 16));
  mock_dds::enqueue_sample(reader, first.data(), first.size());
  mock_dds::enqueue_sample(reader, second.data(), second.size());
  sub->dispatch();

  ASSERT_EQ(kept.size(), 2u);
  EXPECT_NE(kept[0].get(), kept[1].get());
  EXPECT_EQ(serialize(*kept[0]), first);
  EXPECT_EQ(serialize(*kept[1]), second);

  // A later sample must not touch the messages still held.
  const auto third = serialize(make_event(1, 4));
  mock_dds::enqueue_sample(reader, third.data(), third.size());
  sub->dispatch();
  ASSERT_EQ(kept.size(), 3u);
  EXPECT_EQ(serialize(*kept[0]), first);
  EXPECT_EQ(serialize(*kept[1]), second);
  EXPECT_EQ(serialize(*kept[2]), third);

  // Dropping one hands it back: the next sample is deserialized into it.
  const ParameterEvent* recycled = kept[0].get();
  kept.erase(kept.begin());
  const auto fourth = serialize(make_event(1, 2));
  mock_dds::enqueue_sample(reader, fourth.data(), fourth.size());
  sub->dispatch();
  ASSERT_EQ(kept.size(), 3u);
  EXPECT_EQ(kept.back().get(), recycled);
  EXPECT_EQ(serialize(*kept.back()), fourth);
}

TEST_F(SubscriptionTest, OwnershipCallbackReleasesOnAnotherThread) {
  auto node = std::make_shared<rcl::Node>("n");
  std::shared_ptr<const Parameter> held;
  auto sub = node->create_subscription<Parameter>(
      "parameters", [&](std::shared_ptr<const Parameter> m) { held = std::move(m); });
  const dds_entity_t reader = mock_dds::last_reader();

  const auto first = serialize(make_parameter("first", 128));
  mock_dds::enqueue_sample(reader, first.data(), first.size());
  sub->dispatch();
  ASSERT_TRUE(held);
  const Parameter* recycled = held.get();

  std::thread releaser([&held] { held.reset(); });
  releaser.join();

  const auto second = serialize(make_parameter("second", 64));
  mock_dds::enqueue_sample(reader, second.data(), second.size());
  sub->dispatch();
  ASSERT_TRUE(held);
  EXPECT_EQ(held.get(), recycled);  // released elsewhere, reused here
  EXPECT_EQ(serialize(*held), second);
}

TEST_F(SubscriptionTest, OwnedMessageOutlivesSubscription) {
  auto node = std::make_shared<rcl::Node>("n");
  std::shared_ptr<const Counted> held;
  {
    auto sub = node->create_subscription<Counted>(
        "counted", [&](std::shared_ptr<const Counted> m) { held = std::move(m); });
    const dds_entity_t reader = mock_dds::last_reader();
    Counted sample;
    sample.data = {1, 2, 3};
    const auto payload = serialize(sample);
    mock_dds::enqueue_sample(reader, payload.data(), payload.size());
    sub->dispatch();
    ASSERT_TRUE(held);
    EXPECT_EQ(held->data, sample.data);
  }
  node.reset();                         // the subscription and its pool are gone
  EXPECT_EQ(Counted::alive.load(), 1);  // only the held message remains
  held.reset();                         // no pool to return to: plain delete
  EXPECT_EQ(Counted::alive.load(), 0);
}

TEST_F(SubscriptionTest, IdleOwnedMessagesAreBounded) {
  auto node = std::make_shared<rcl::Node>("n");
  std::vector<std::shared_ptr<const Counted>> kept;
  auto sub = node->create_subscription<Counted>(
      "counted",
      [&](std::shared_ptr<const Counted> m) { kept.push_back(std::move(m)); });
  const dds_entity_t reader = mock_dds::last_reader();

  Counted sample;
  sample.data.assign(64, 0xAB);
  const auto payload = serialize(sample);
  for (int i = 0; i < 40; ++i) {
    mock_dds::enqueue_sample(reader, payload.data(), payload.size());
  }
  sub->dispatch();
  ASSERT_EQ(kept.size(), 40u);

  kept.clear();  // all 40 handed back at once
  const int alive = Counted::alive.load();
  EXPECT_GT(alive, 0);   // a few stay idle for the next samples
  EXPECT_LT(alive, 40);  // the rest went back to the allocator
}

}  // namespace

namespace rcl {

template <>
struct MessageType<Counted> {
  static const char* dds_name() { return "test::msg::dds_::Counted_"; }
};

}  // namespace rcl
