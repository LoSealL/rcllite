// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#include "rcllite/executor.hpp"

#include <algorithm>
#include <condition_variable>
#include <cstring>
#include <deque>
#include <functional>
#include <map>
#include <mutex>
#include <set>
#include <thread>
#include <utility>
#include <vector>

#include "rcllite/dispatch_context.hpp"
#include "rcllite/exception.hpp"
#include "rcllite/logging.hpp"

namespace rcl {

namespace {
constexpr dds_attach_t kCancelAttachment = 1;
constexpr dds_attach_t kWakeAttachment = 2;
}  // namespace

namespace detail {

/// A single FIFO writer thread per executor.  A DDS write from a callback
/// can park on a full bounded reader; running it here leaves the executor
/// free to drain that reader instead of waiting on itself.
class DeferredWriter {
 public:
  DeferredWriter() = default;
  ~DeferredWriter() { stop(); }

  DeferredWriter(const DeferredWriter&) = delete;
  DeferredWriter& operator=(const DeferredWriter&) = delete;

  /// Copy payload bytes into a pooled buffer (large allocations are costly
  /// per frame on Windows; pooled buffers stay mapped and warm).
  DeferredPayload copy_payload(const uint8_t* data, size_t size) {
    DeferredPayload out;
    {
      std::lock_guard<std::mutex> lock(mtx_);
      auto best = free_payloads_.end();
      for (auto it = free_payloads_.begin(); it != free_payloads_.end(); ++it) {
        if (it->bytes.capacity() >= size &&
            (best == free_payloads_.end() ||
             it->bytes.capacity() < best->bytes.capacity())) {
          best = it;
        }
      }
      if (best != free_payloads_.end()) {
        out = std::move(*best);
        free_payloads_.erase(best);
      }
    }
    if (out.bytes.capacity() < size) {
      out.bytes = std::vector<uint8_t>(data, data + size);
    } else {
      if (out.bytes.size() < size) {
        out.bytes.resize(size);
      }
      if (size > 0) {
        std::memcpy(out.bytes.data(), data, size);
      }
    }
    out.size = size;
    return out;
  }

  void post(DeferredPayload payload,
            std::function<void(const uint8_t*, size_t)> write) {
    {
      std::lock_guard<std::mutex> lock(mtx_);
      if (!thread_.joinable()) {
        thread_ = std::thread([this] { loop(); });
      }
      writes_.push_back(Task{std::move(payload), std::move(write)});
    }
    cv_.notify_one();
  }

  bool idle() const {
    std::lock_guard<std::mutex> lock(mtx_);
    return writes_.empty() && !busy_;
  }

  void stop() {
    {
      std::lock_guard<std::mutex> lock(mtx_);
      stop_ = true;
    }
    cv_.notify_all();
    if (thread_.joinable()) {
      thread_.join();
    }
  }

 private:
  struct Task {
    DeferredPayload payload;
    std::function<void(const uint8_t*, size_t)> write;
  };

  static constexpr size_t kMaxPooledBuffers = 8;
  static constexpr size_t kMaxPooledCapacity = 16u << 20;

  void recycle(DeferredPayload payload) {
    if (payload.bytes.capacity() > kMaxPooledCapacity) {
      return;
    }
    std::lock_guard<std::mutex> lock(mtx_);
    if (free_payloads_.size() < kMaxPooledBuffers) {
      free_payloads_.push_back(std::move(payload));
    }
  }

  void loop() {
    for (;;) {
      Task task;
      {
        std::unique_lock<std::mutex> lock(mtx_);
        cv_.wait(lock, [this] { return stop_ || !writes_.empty(); });
        if (writes_.empty()) {
          return;
        }
        task = std::move(writes_.front());
        writes_.pop_front();
        busy_ = true;
      }
      try {
        if (task.write) {
          task.write(task.payload.bytes.data(), task.payload.size);
        }
      } catch (const std::exception& e) {
        RCLLITE_LOGE("deferred write failed: {}", e.what());
      } catch (...) {
        RCLLITE_LOGE("deferred write failed: unknown exception");
      }
      recycle(std::move(task.payload));
      {
        std::lock_guard<std::mutex> lock(mtx_);
        busy_ = false;
      }
    }
  }

  mutable std::mutex mtx_;
  std::condition_variable cv_;
  std::deque<Task> writes_;
  std::vector<DeferredPayload> free_payloads_;
  std::thread thread_;
  bool busy_ = false;
  bool stop_ = false;
};

namespace {
thread_local DeferredWriter* g_dispatch_writer = nullptr;
}  // namespace

bool in_executor_dispatch() { return g_dispatch_writer != nullptr; }

DeferredPayload copy_deferred_payload(const uint8_t* data, size_t size) {
  if (g_dispatch_writer == nullptr) {
    DeferredPayload out;
    out.bytes = std::vector<uint8_t>(data, data + size);
    out.size = size;
    return out;
  }
  return g_dispatch_writer->copy_payload(data, size);
}

void post_deferred_write(DeferredPayload payload,
                         std::function<void(const uint8_t*, size_t)> write) {
  if (g_dispatch_writer == nullptr) {
    if (write) {
      write(payload.bytes.data(), payload.size);
    }
    return;
  }
  g_dispatch_writer->post(std::move(payload), std::move(write));
}

DispatchScope::DispatchScope(DeferredWriter* writer) : previous_(g_dispatch_writer) {
  g_dispatch_writer = writer;
}

DispatchScope::~DispatchScope() { g_dispatch_writer = previous_; }

}  // namespace detail

Executor::Executor() : deferred_(std::make_unique<detail::DeferredWriter>()) {
  waitset_ = dds_create_waitset(DDS_CYCLONEDDS_HANDLE);
  if (waitset_ < 0) {
    throw Error(vila::InternalError("dds_create_waitset failed"));
  }
  if (dds_waitset_attach(waitset_, cancel_guard_.handle(), kCancelAttachment) < 0 ||
      dds_waitset_attach(waitset_, wake_guard_.handle(), kWakeAttachment) < 0) {
    throw Error(vila::InternalError("failed to attach executor guards"));
  }
}

Executor::~Executor() {
  if (deferred_) {
    // A deferred write may park on a full bounded reader of this executor.
    // Keep draining incoming samples (without callbacks) until those writes
    // finish, then stop the writer thread.
    constexpr size_t kDrainBatch = 64;
    dds_attach_t triggered[kDrainBatch];
    while (!deferred_->idle()) {
      const dds_return_t n =
          dds_waitset_wait(waitset_, triggered, kDrainBatch, DDS_MSECS(10));
      if (n <= 0) {
        continue;
      }
      const size_t count =
          static_cast<size_t>(n) < kDrainBatch ? static_cast<size_t>(n) : kDrainBatch;
      for (size_t i = 0; i < count; ++i) {
        const dds_attach_t id = triggered[i];
        if (id == kCancelAttachment) {
          cancel_guard_.take();
          continue;
        }
        if (id == kWakeAttachment) {
          wake_guard_.take();
          continue;
        }
        std::shared_ptr<EntityBase> entity;
        std::shared_ptr<Node> node;
        {
          std::lock_guard<std::mutex> lock(nodes_mtx_);
          const auto it = attached_.find(id);
          if (it != attached_.end()) {
            entity = it->second.entity;
            node = it->second.node;
          }
        }
        if (entity) {
          try {
            entity->discard();
          } catch (const std::exception& e) {
            RCLLITE_LOGW("discard failed during executor teardown: {}", e.what());
          }
        } else if (node) {
          node->change_guard().take();
        }
      }
    }
    deferred_->stop();
  }
  if (waitset_ >= 0) {
    dds_delete(waitset_);
  }
}

void Executor::add_node(std::shared_ptr<Node> node) {
  {
    std::lock_guard<std::mutex> lock(nodes_mtx_);
    if (std::find(nodes_.begin(), nodes_.end(), node) == nodes_.end()) {
      node_epochs_.erase(node.get());
      nodes_.push_back(std::move(node));
    }
    reconcile_locked();
  }
  // Interrupt a concurrently running wait so the new attachments take
  // effect immediately; the wake guard carries no cancel semantics.
  wake_guard_.trigger();
}

void Executor::remove_node(const std::shared_ptr<Node>& node) {
  std::lock_guard<std::mutex> lock(nodes_mtx_);
  nodes_.erase(std::remove(nodes_.begin(), nodes_.end(), node), nodes_.end());
  node_epochs_.erase(node.get());
  reconcile_locked();
  wake_guard_.trigger();
}

void Executor::add_waitable(std::shared_ptr<EntityBase> entity) {
  {
    std::lock_guard<std::mutex> lock(nodes_mtx_);
    if (std::find(waitables_.begin(), waitables_.end(), entity) == waitables_.end()) {
      waitables_.push_back(std::move(entity));
    }
    reconcile_locked();
  }
  wake_guard_.trigger();
}

void Executor::remove_waitable(const std::shared_ptr<EntityBase>& entity) {
  std::lock_guard<std::mutex> lock(nodes_mtx_);
  waitables_.erase(std::remove(waitables_.begin(), waitables_.end(), entity),
                   waitables_.end());
  reconcile_locked();
  wake_guard_.trigger();
}

void Executor::reconcile_locked() {
  // Desired attachment set keyed by condition handle (unique per entity).
  std::map<dds_entity_t, Attached> desired;
  for (const auto& node : nodes_) {
    desired[node->change_guard().handle()] =
        Attached{node->change_guard().handle(), node, nullptr};
    for (const auto& entity : node->entities()) {
      desired[entity->condition()] = Attached{entity->condition(), node, entity};
    }
    node_epochs_[node.get()] = node->entity_epoch();
  }
  for (const auto& entity : waitables_) {
    desired[entity->condition()] = Attached{entity->condition(), nullptr, entity};
  }

  // Detach conditions that dropped out of the desired set.
  std::set<dds_entity_t> current;
  for (const auto& [id, att] : attached_) {
    current.insert(att.cond);
  }
  std::vector<dds_attach_t> stale;
  for (const auto& [id, att] : attached_) {
    if (desired.find(att.cond) == desired.end()) {
      dds_waitset_detach(waitset_, att.cond);
      stale.push_back(id);
    }
  }
  for (dds_attach_t id : stale) {
    attached_.erase(id);
  }

  // Attach conditions not yet attached; ids stay stable per attachment.
  for (const auto& [cond, att] : desired) {
    if (current.insert(cond).second) {
      ++next_attach_id_;
      if (dds_waitset_attach(waitset_, cond,
                             static_cast<dds_attach_t>(next_attach_id_)) < 0) {
        current.erase(cond);  // condition vanished concurrently; skip
        continue;
      }
      attached_[static_cast<dds_attach_t>(next_attach_id_)] = att;
    }
  }
}

bool Executor::wait_and_process(dds_duration_t timeout) {
  {
    std::lock_guard<std::mutex> lock(nodes_mtx_);
    bool changed = attached_.empty() && !nodes_.empty();
    for (const auto& node : nodes_) {
      auto it = node_epochs_.find(node.get());
      if (it == node_epochs_.end() || it->second != node->entity_epoch()) {
        changed = true;
        break;
      }
    }
    if (changed) {
      reconcile_locked();
    }
  }

  constexpr size_t kMaxTriggers = 64;
  dds_attach_t triggered[kMaxTriggers];
  const dds_return_t n = dds_waitset_wait(waitset_, triggered, kMaxTriggers, timeout);
  if (n < 0) {
    throw Error(vila::InternalError("dds_waitset_wait failed: {}", n));
  }
  if (n == 0) {
    return false;
  }

  bool did_work = false;
  for (size_t i = 0; i < static_cast<size_t>(n); ++i) {
    const dds_attach_t id = triggered[i];
    if (id == kCancelAttachment) {
      cancel_guard_.take();
      cancel_requested_ = true;
    } else if (id == kWakeAttachment) {
      wake_guard_.take();
    } else {
      std::shared_ptr<EntityBase> entity;
      {
        std::lock_guard<std::mutex> lock(nodes_mtx_);
        const auto it = attached_.find(id);
        if (it != attached_.end()) {
          entity = it->second.entity;
        }
      }
      if (entity) {
        try {
          detail::DispatchScope scope(deferred_.get());
          entity->dispatch();
        } catch (const std::exception& e) {
          RCLLITE_LOGE("dispatch error: {}", e.what());
        }
        did_work = true;
      }
    }
  }

  // Absorb node change guards; the next wait_and_process reconciles.
  {
    std::lock_guard<std::mutex> lock(nodes_mtx_);
    for (const auto& node : nodes_) {
      node->change_guard().take();
    }
  }
  return did_work;
}

void Executor::spin() {
  cancel_requested_ = false;
  while (!cancel_requested_.load()) {
    wait_and_process(DDS_INFINITY);
  }
}

bool Executor::spin_once(std::chrono::nanoseconds timeout) {
  const dds_duration_t dds_timeout =
      timeout.count() < 0 ? DDS_INFINITY : static_cast<dds_duration_t>(timeout.count());
  return wait_and_process(dds_timeout);
}

bool Executor::spin_some() {
  bool did_work = false;
  while (wait_and_process(0)) {
    did_work = true;
  }
  return did_work;
}

void Executor::cancel() {
  cancel_requested_ = true;
  cancel_guard_.trigger();
}

void spin(std::shared_ptr<Node> node) {
  Executor exec;
  exec.add_node(std::move(node));
  exec.spin();
}

}  // namespace rcl
