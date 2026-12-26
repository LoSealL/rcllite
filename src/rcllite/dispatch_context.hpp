// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#ifndef RCLLITE_DISPATCH_CONTEXT_HPP_
#define RCLLITE_DISPATCH_CONTEXT_HPP_

#include <cstddef>
#include <functional>
#include <vector>

namespace rcl {
namespace detail {

class DeferredWriter;

/// A serialized payload copy owned by the deferred writer's buffer pool.
struct DeferredPayload {
  std::vector<uint8_t> bytes;  // high-water storage, reused across writes
  size_t size = 0;             // valid payload bytes
};

/// True while the current thread is running an entity's dispatch() on an
/// Executor.  Writes issued from that context must not block: the executor
/// is also the thread that drains every in-process bounded reader, so a
/// blocking write could wait for a reader only this thread can drain.
bool in_executor_dispatch();

/// Copy one serialized payload into an executor-pooled buffer.
DeferredPayload copy_deferred_payload(const uint8_t* data, size_t size);

/// Queue one write for the executor's deferred writer thread (FIFO order).
/// The payload buffer returns to the pool after the write completes.
void post_deferred_write(DeferredPayload payload,
                         std::function<void(const uint8_t*, size_t)> write);

/// Binds an executor's deferred writer to the current thread for the
/// lifetime of the scope (the executor installs it around dispatch()).
class DispatchScope {
 public:
  explicit DispatchScope(DeferredWriter* writer);
  ~DispatchScope();

  DispatchScope(const DispatchScope&) = delete;
  DispatchScope& operator=(const DispatchScope&) = delete;

 private:
  DeferredWriter* previous_;
};

}  // namespace detail
}  // namespace rcl

#endif  // RCLLITE_DISPATCH_CONTEXT_HPP_
