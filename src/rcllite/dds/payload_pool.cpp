// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#include "rcllite/dds/payload_pool.hpp"

#include <utility>

namespace rcl {
namespace dds {

PayloadPool::PayloadPool(size_t budget_bytes) : budget_bytes_(budget_bytes) {}

std::vector<uint8_t> PayloadPool::acquire(size_t size) {
  std::vector<uint8_t> buffer;
  {
    std::lock_guard<std::mutex> lock(mtx_);
    const size_t none = idle_.size();
    size_t best = none;   // smallest buffer already holding `size` bytes
    size_t spare = none;  // smallest one that can grow to `size` in place
    for (size_t i = 0; i < idle_.size(); ++i) {
      if (idle_[i].size() >= size) {
        if (best == none || idle_[i].size() < idle_[best].size()) {
          best = i;
        }
      } else if (idle_[i].capacity() >= size &&
                 (spare == none || idle_[i].capacity() < idle_[spare].capacity())) {
        spare = i;
      }
    }
    const size_t pick = best != none ? best : spare;
    if (pick != none) {
      const size_t last = idle_.size() - 1;
      buffer = std::move(idle_[pick]);
      idle_bytes_ -= buffer.capacity();
      if (pick != last) {
        idle_[pick] = std::move(idle_[last]);
      }
      idle_.pop_back();
    }
  }
  // A recycled buffer that already holds enough only truncates; one that
  // has to grow zero-fills the new tail but does not reallocate.  A steady
  // stream of same-sized samples pays neither.
  buffer.resize(size);
  return buffer;
}

void PayloadPool::release(std::vector<uint8_t>&& buffer) {
  const size_t bytes = buffer.capacity();
  if (bytes == 0) {
    return;
  }
  std::lock_guard<std::mutex> lock(mtx_);
  if (bytes > budget_bytes_ - idle_bytes_) {
    return;
  }
  idle_bytes_ += bytes;
  idle_.push_back(std::move(buffer));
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
