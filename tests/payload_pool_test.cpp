// Unit tests for the serdata payload pool: recycling, best-fit selection,
// the idle budget, concurrent release, and the padded payload the serdata
// path builds on top of it.  Mock ddsc, no network, deterministic.
#include "rcllite/dds/payload_pool.hpp"

#include <gtest/gtest.h>

#include <atomic>
#include <cstdint>
#include <cstring>
#include <thread>
#include <utility>
#include <vector>

#include "mock/mock_ddsc.h"
#include "rcllite/dds/raw_serdata.hpp"

namespace {

using rcl::dds::PayloadPool;

class PayloadPoolTest : public ::testing::Test {
 protected:
  void SetUp() override { mock_dds::reset(); }
};

TEST_F(PayloadPoolTest, AcquireReturnsTheRequestedSize) {
  PayloadPool pool;
  EXPECT_EQ(pool.acquire(100).size(), 100u);
  EXPECT_EQ(pool.acquire(0).size(), 0u);
  EXPECT_EQ(pool.idle_bytes(), 0u);
}

TEST_F(PayloadPoolTest, ReleasedBufferIsReused) {
  PayloadPool pool(1u << 20);
  auto first = pool.acquire(4096);
  const size_t capacity = first.capacity();
  const uint8_t* storage = first.data();
  pool.release(std::move(first));
  EXPECT_EQ(pool.idle_bytes(), capacity);

  auto second = pool.acquire(4096);
  EXPECT_EQ(pool.idle_bytes(), 0u);
  EXPECT_EQ(second.capacity(), capacity);
  EXPECT_EQ(second.data(), storage);  // the same memory, already faulted in
}

TEST_F(PayloadPoolTest, SmallestSufficientBufferWins) {
  PayloadPool pool(1u << 20);
  auto small = pool.acquire(64);
  auto large = pool.acquire(4096);
  const size_t small_capacity = small.capacity();
  const size_t large_capacity = large.capacity();
  pool.release(std::move(large));
  pool.release(std::move(small));

  auto got = pool.acquire(32);
  EXPECT_EQ(got.capacity(), small_capacity);  // the large one stays available
  EXPECT_EQ(pool.idle_bytes(), large_capacity);
}

TEST_F(PayloadPoolTest, TruncatedLargeBufferIsNotPinnedBySmallSamples) {
  PayloadPool pool(1u << 20);
  auto large = pool.acquire(4096);
  const uint8_t* large_storage = large.data();
  pool.release(std::move(large));

  // A small sample borrows the large buffer and leaves it idle truncated.
  auto truncated = pool.acquire(32);
  ASSERT_EQ(truncated.data(), large_storage);
  auto small = pool.acquire(64);
  const size_t small_capacity = small.capacity();
  pool.release(std::move(truncated));
  pool.release(std::move(small));

  // The next small sample takes the small buffer (capacity decides, not the
  // truncated size)...
  auto got = pool.acquire(16);
  EXPECT_EQ(got.capacity(), small_capacity);
  // ... and the large one is still there for the next large sample.
  auto big = pool.acquire(4096);
  EXPECT_EQ(big.data(), large_storage);
  EXPECT_EQ(big.size(), 4096u);
  EXPECT_EQ(pool.idle_count(), 0u);
}

TEST_F(PayloadPoolTest, IdleBufferCountIsBounded) {
  PayloadPool pool(1u << 30);
  std::vector<std::vector<uint8_t>> held;
  for (size_t i = 0; i < PayloadPool::kMaxIdleBuffers * 4; ++i) {
    held.push_back(pool.acquire(16));
  }
  for (auto& buffer : held) {
    pool.release(std::move(buffer));
  }
  EXPECT_EQ(pool.idle_count(), PayloadPool::kMaxIdleBuffers);
  EXPECT_LE(pool.idle_bytes(), pool.budget_bytes());
}

TEST_F(PayloadPoolTest, BufferGrowsInPlaceWhenItsCapacityAllows) {
  PayloadPool pool(1u << 20);
  auto buffer = pool.acquire(4096);
  const uint8_t* storage = buffer.data();
  pool.release(std::move(buffer));

  auto truncated = pool.acquire(2048);  // no reallocation
  EXPECT_EQ(truncated.data(), storage);
  pool.release(std::move(truncated));

  auto grown = pool.acquire(4096);  // back to full size, still in place
  EXPECT_EQ(grown.data(), storage);
  EXPECT_EQ(grown.size(), 4096u);
}

TEST_F(PayloadPoolTest, OverBudgetBuffersAreDropped) {
  PayloadPool pool(4096);
  auto fits = pool.acquire(4096);
  const size_t fits_capacity = fits.capacity();
  pool.release(std::move(fits));
  ASSERT_EQ(pool.idle_bytes(), fits_capacity);

  auto second = pool.acquire(2048);
  pool.release(std::move(second));
  EXPECT_EQ(pool.idle_bytes(), fits_capacity);  // no room left: handed back

  auto huge = pool.acquire(1u << 20);
  pool.release(std::move(huge));
  EXPECT_EQ(pool.idle_bytes(), fits_capacity);  // larger than the whole budget
}

TEST_F(PayloadPoolTest, EmptyBufferIsIgnored) {
  PayloadPool pool;
  pool.release(std::vector<uint8_t>());
  EXPECT_EQ(pool.idle_bytes(), 0u);
}

TEST_F(PayloadPoolTest, ConcurrentAcquireAndReleaseStaysWithinBudget) {
  PayloadPool pool(1u << 20);
  std::atomic<bool> failed{false};
  std::vector<std::thread> threads;
  for (int t = 0; t < 4; ++t) {
    threads.emplace_back([&pool, &failed, t] {
      for (int i = 0; i < 2000; ++i) {
        const size_t size = static_cast<size_t>((i + t) % 16 + 1) * 1024;
        auto buffer = pool.acquire(size);
        if (buffer.size() != size) {
          failed.store(true);
        }
        pool.release(std::move(buffer));
      }
    });
  }
  for (auto& thread : threads) {
    thread.join();
  }
  EXPECT_FALSE(failed.load());
  EXPECT_LE(pool.idle_bytes(), pool.budget_bytes());
  EXPECT_LE(pool.idle_count(), PayloadPool::kMaxIdleBuffers);
}

TEST_F(PayloadPoolTest, SerdataPayloadIsCopiedAndPadded) {
  auto* type = rcl::dds::create_raw_sertype("test::msg::dds_::Blob_");
  ASSERT_NE(type, nullptr);

  // 7 bytes -> 1 pad byte; then 6 bytes -> 2 pad bytes on a recycled buffer.
  const std::vector<uint8_t> seven = {0x00, 0x01, 0x00, 0x00, 0xAA, 0xBB, 0xCC};
  const std::vector<uint8_t> six = {0x00, 0x01, 0x00, 0x00, 0x11, 0x22};
  for (const auto& blob : {seven, six}) {
    auto* d = rcl::dds::raw_serdata_from_blob(type, blob.data(), blob.size());
    ASSERT_NE(d, nullptr);
    const size_t padded = (blob.size() + 3) / 4 * 4;
    ASSERT_EQ(rcl::dds::raw_serdata_payload_size(d), padded);
    const uint8_t* payload = rcl::dds::raw_serdata_payload(d);
    EXPECT_EQ(std::memcmp(payload, blob.data(), blob.size()), 0);
    for (size_t i = blob.size(); i < padded; ++i) {
      EXPECT_EQ(payload[i], 0) << "pad byte " << i << " is not zero";
    }
    ddsi_serdata_unref(d);  // last reference: the buffer goes back to the pool
  }
  type->ops->free(type);
}

}  // namespace
