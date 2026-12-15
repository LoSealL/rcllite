// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
//
// Free list of opaque-CDR payload buffers shared by the serdata path.
#ifndef RCLLITE_DDS_PAYLOAD_POOL_HPP_
#define RCLLITE_DDS_PAYLOAD_POOL_HPP_

#include <cstddef>
#include <cstdint>
#include <mutex>
#include <vector>

namespace rcl {
namespace dds {

/// Recycles the payload buffers of opaque-CDR serdata.  Without it every
/// sample allocates and first-touches a fresh buffer, which for
/// multi-megabyte payloads costs far more than the copy itself; a recycled
/// buffer only pays for the copy.  Thread-safe: buffers are released on
/// whichever thread drops the last serdata reference.
class PayloadPool {
 public:
  /// Idle buffers are kept while their total capacity stays within this
  /// budget and their number within kMaxIdleBuffers; anything else goes
  /// back to the allocator.
  static constexpr size_t kDefaultBudgetBytes = 256u << 20u;
  static constexpr size_t kMaxIdleBuffers = 64;

  explicit PayloadPool(size_t budget_bytes = kDefaultBudgetBytes);

  PayloadPool(const PayloadPool&) = delete;
  PayloadPool& operator=(const PayloadPool&) = delete;

  /// A buffer of exactly `size` bytes.  A recycled buffer keeps its old
  /// contents (only a grown tail is zero-filled); the caller overwrites it.
  /// The smallest idle buffer that can hold `size` wins, so a stream of
  /// small samples does not pin the buffers a large one needs.
  std::vector<uint8_t> acquire(size_t size);

  /// Offer a buffer for reuse.  Dropped when the pool is full.  Never
  /// throws: it runs inside CycloneDDS' C serdata free callback.
  void release(std::vector<uint8_t>&& buffer) noexcept;

  size_t budget_bytes() const { return budget_bytes_; }

  /// Number and total capacity of the buffers currently held idle
  /// (diagnostics and tests).
  size_t idle_count() const;
  size_t idle_bytes() const;

 private:
  const size_t budget_bytes_;

  mutable std::mutex mtx_;
  // Sized once to kMaxIdleBuffers, the first idle_count_ slots in use:
  // release() must not throw, so it assigns into a slot instead of growing.
  std::vector<std::vector<uint8_t>> idle_;
  size_t idle_count_ = 0;
  size_t idle_bytes_ = 0;
};

/// The process-wide pool the serdata path uses.
PayloadPool& shared_payload_pool();

}  // namespace dds
}  // namespace rcl

#endif  // RCLLITE_DDS_PAYLOAD_POOL_HPP_
