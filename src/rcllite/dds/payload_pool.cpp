// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#include "rcllite/dds/payload_pool.hpp"

#include <utility>

namespace rcl {
namespace dds {

PayloadPool::PayloadPool(size_t budget_bytes) : budget_bytes_(budget_bytes) {
  // release() must not throw, so the idle list never grows: it is sized
  // once here and release() assigns into a free slot.
  idle_.resize(kMaxIdleBuffers);
}

std::vector<uint8_t> PayloadPool::acquire(size_t size) {
  std::vector<uint8_t> buffer;
  {
    std::lock_guard<std::mutex> lock(mtx_);
    const size_t none = idle_count_;
    size_t pick = none;
    for (size_t i = 0; i < idle_count_; ++i) {
      if (idle_[i].capacity() < size) {
        continue;
      }
      // Smallest capacity that holds `size`, so small samples do not pin
      // the buffers large ones need; among equals the one that already
      // holds the most, which saves zero-filling the grown tail.
      if (pick == none || idle_[i].capacity() < idle_[pick].capacity() ||
          (idle_[i].capacity() == idle_[pick].capacity() &&
           idle_[i].size() > idle_[pick].size())) {
        pick = i;
      }
    }
    if (pick != none) {
      const size_t last = idle_count_ - 1;
      buffer = std::move(idle_[pick]);
      idle_bytes_ -= buffer.capacity();
      if (pick != last) {
        idle_[pick] = std::move(idle_[last]);
      }
      --idle_count_;
    }
  }
  // A recycled buffer that already holds enough only truncates; one that
  // has to grow zero-fills the new tail but does not reallocate.  A steady
  // stream of same-sized samples pays neither.
  buffer.resize(size);
  return buffer;
}

void PayloadPool::release(std::vector<uint8_t>&& buffer) noexcept {
  const size_t bytes = buffer.capacity();
  if (bytes == 0) {
    return;
  }
  std::lock_guard<std::mutex> lock(mtx_);
  if (idle_count_ >= kMaxIdleBuffers || bytes > budget_bytes_ - idle_bytes_) {
    return;
  }
  idle_[idle_count_++] = std::move(buffer);  // move assignment: cannot throw
  idle_bytes_ += bytes;
}

size_t PayloadPool::idle_count() const {
  std::lock_guard<std::mutex> lock(mtx_);
  return idle_count_;
}

size_t PayloadPool::idle_bytes() const {
  std::lock_guard<std::mutex> lock(mtx_);
  return idle_bytes_;
}

PayloadPool& shared_payload_pool() {
  // Leaked on purpose: serdata can still be freed while static objects are
  // being destroyed.
  static PayloadPool* pool = new PayloadPool();
  return *pool;
}

}  // namespace dds
}  // namespace rcl
