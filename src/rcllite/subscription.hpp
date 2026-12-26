// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#ifndef RCLLITE_SUBSCRIPTION_HPP_
#define RCLLITE_SUBSCRIPTION_HPP_

#include <atomic>
#include <cstddef>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

#include "rcllite/cdr.hpp"
#include "rcllite/dds/entities.hpp"
#include "rcllite/exception.hpp"
#include "rcllite/logging.hpp"
#include "rcllite/msg_traits.hpp"
#include "rcllite/node.hpp"

namespace rcl {

/// Subscription with two callback flavours.
///
/// `Callback` gets a `const MessageT&` that is only valid for the duration
/// of the call: it is deserialized into a scratch message the subscription
/// reuses for every sample.  `MessageT::deserialize` therefore has to assign
/// every field (the generated code does) — a field it leaves alone keeps
/// the previous sample's value instead of a default-constructed one.
///
/// `OwnCallback` gets a `std::shared_ptr<const MessageT>` it may keep for as
/// long as it needs and drop on any thread: queueing a message costs a
/// reference count instead of a copy.  The message returns to the
/// subscription's pool once the last holder lets go.
template <typename MessageT>
class Subscription : public EntityBase {
 public:
  using Callback = std::function<void(const MessageT&)>;
  using OwnCallback = std::function<void(std::shared_ptr<const MessageT>)>;

  Subscription(dds::Participant& ppant, const std::string& ros_topic, Callback callback,
               const QoS& qos)
      : ros_topic_(ros_topic), callback_(std::move(callback)) {
    reader_ = std::make_unique<dds::Reader>(ppant.handle(), ppant.subscriber(),
                                            ros_to_dds_topic_name(ros_topic),
                                            MessageType<MessageT>::dds_name(), qos);
  }

  Subscription(dds::Participant& ppant, const std::string& ros_topic,
               OwnCallback callback, const QoS& qos)
      : Subscription(ppant, ros_topic, Callback(), qos) {
    own_callback_ = std::move(callback);
    pool_ = std::make_shared<MessagePool>();
  }

  const std::string& get_topic_name() const { return ros_topic_; }

  dds_entity_t condition() const override { return reader_->read_condition(); }

  void discard() override {
    reader_->take([](const uint8_t*, size_t, const dds_sample_info_t&) {});
  }

  /// Drain all received samples, deserializing and invoking the callback.
  void dispatch() override {
    reader_->take(
        [this](const uint8_t* payload, size_t size, const dds_sample_info_t&) {
          try {
            CdrReader r(payload, size);
            if (own_callback_) {
              std::shared_ptr<MessageT> msg = pool_->acquire();
              if (MessageT::deserialize(*msg, r)) {
                own_callback_(std::move(msg));
              }
            } else {
              deliver(r);
            }
          } catch (const std::exception& e) {
            RCLLITE_LOGW("dropping malformed sample: {}", e.what());
          }
        });
  }

 private:
  /// Idle messages for the ownership callback.  A callback that keeps its
  /// shared_ptr queues the message instead of copying it; whoever drops the
  /// last reference hands it back here.  Only a bounded number stays idle.
  class MessagePool : public std::enable_shared_from_this<MessagePool> {
   public:
    MessagePool() { idle_.resize(kMaxIdleMessages); }

    std::shared_ptr<MessageT> acquire() {
      std::unique_ptr<MessageT> msg;
      {
        std::lock_guard<std::mutex> lock(mtx_);
        if (idle_count_ > 0) {
          msg = std::move(idle_[--idle_count_]);
        }
      }
      if (!msg) {
        msg = std::make_unique<MessageT>();
      }
      // The deleter holds a weak reference: a message outliving its
      // subscription is deleted instead of recycled.
      std::weak_ptr<MessagePool> pool = this->shared_from_this();
      return std::shared_ptr<MessageT>(msg.release(), [pool](MessageT* m) {
        if (std::shared_ptr<MessagePool> alive = pool.lock()) {
          alive->recycle(m);
        } else {
          delete m;
        }
      });
    }

   private:
    /// Runs inside a shared_ptr deleter, so it must not throw: it only
    /// move-assigns into a slot of the fixed-size idle list.
    void recycle(MessageT* msg) noexcept {
      std::unique_ptr<MessageT> owned(msg);
      std::lock_guard<std::mutex> lock(mtx_);
      if (idle_count_ < kMaxIdleMessages) {
        idle_[idle_count_++] = std::move(owned);
      }
    }

    static constexpr size_t kMaxIdleMessages = 8;

    std::mutex mtx_;
    // Sized once; the first idle_count_ slots are in use.
    std::vector<std::unique_ptr<MessageT>> idle_;
    size_t idle_count_ = 0;
  };

  /// Deserialize into the reusable scratch and run the callback on it.  The
  /// scratch stays checked out for the whole callback, so a callback that
  /// re-enters this subscription's dispatch (or a second executor
  /// dispatching it concurrently) gets a message of its own.  A sample that
  /// fails to deserialize leaves the scratch partly overwritten; the next
  /// one rewrites every field.
  void deliver(CdrReader& r) {
    if (scratch_busy_.exchange(true)) {
      MessageT msg{};
      if (MessageT::deserialize(msg, r)) {
        callback_(msg);
      }
      return;
    }
    struct Release {
      std::atomic<bool>& busy;
      ~Release() { busy.store(false); }
    } release{scratch_busy_};
    if (MessageT::deserialize(scratch_, r)) {
      callback_(scratch_);
    }
  }

  std::string ros_topic_;
  Callback callback_;
  OwnCallback own_callback_;
  std::shared_ptr<MessagePool> pool_;
  std::unique_ptr<dds::Reader> reader_;

  // Reused across samples by the const& callback: a stream of large
  // messages then pays neither the allocation nor the first-touch page
  // faults of a message per sample.
  MessageT scratch_;
  std::atomic<bool> scratch_busy_{false};
};

}  // namespace rcl

#endif  // RCLLITE_SUBSCRIPTION_HPP_
