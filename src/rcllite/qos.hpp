// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#ifndef RCLLITE_QOS_HPP_
#define RCLLITE_QOS_HPP_

#include <chrono>
#include <cstddef>
#include <cstdint>

namespace rcl {

/// The subset of rmw_qos_profile_t that is meaningful for rcllite.
/// Defaults mirror rmw_qos_profile_default (reliable / volatile / keep-last 10).
struct QoS {
  enum class Reliability : uint8_t { BestEffort, Reliable };
  enum class Durability : uint8_t { Volatile, TransientLocal };
  enum class History : uint8_t { KeepLast, KeepAll };
  /// Publisher-side flow control (not a DDS wire property): when the in-flight
  /// window is full, block until the matched readers acknowledge instead of
  /// overwriting the oldest sample.  Writer-only; requires Reliable + KeepLast.
  enum class Wait : uint8_t { None, Forever, Timeout };

  Reliability reliability = Reliability::Reliable;
  Durability durability = Durability::Volatile;
  History history = History::KeepLast;
  size_t depth = 10;
  /// Reader-side cap (0 = unlimited): with a cap the reader runs keep-all +
  /// resource limits and rejects samples once full.  A reliable publisher's
  /// ack wait then stalls instead of the reader silently overwriting.
  size_t max_samples = 0;
  Wait wait = Wait::None;
  std::chrono::nanoseconds wait_timeout{0};

  QoS& set_best_effort() {
    reliability = Reliability::BestEffort;
    return *this;
  }
  QoS& set_transient_local() {
    durability = Durability::TransientLocal;
    return *this;
  }
  QoS& keep_last(size_t d) {
    history = History::KeepLast;
    depth = d;
    return *this;
  }
  /// Reader-side bounded box: keep at most `n` samples and refuse new ones
  /// once full, so a paired `wait_for()` publisher stalls instead of data
  /// being overwritten.  Continuous streams only: one-shot latches (done,
  /// calibration, model paths) must stay keep-last for late joiners.  Pair
  /// with `wait_for`, never `wait_forever`.
  ///
  /// A stalled consumer costs at most one second per write.  rcllite pins the
  /// reliability `max_blocking_time` at 1 s (`make_dds_qos`,
  /// `src/rcllite/dds/entities.cpp`): when a local (same-process) reader like
  /// this one is full, CycloneDDS retries the delivery for at most about a
  /// second, then `dds_writecdr` fails -- `publish` throws `rcl::Error` and
  /// the sample is NOT written (it does not return false).  The cap does not
  /// touch the ack-based flow control of `wait_for()` / `wait_forever()`
  /// (`dds_wait_for_acks`), which keeps waiting for acknowledgements.
  ///
  /// The same cap bounds TEARDOWN, because the retry happens inside the write
  /// call and that call holds the writer entity: without a cap, any
  /// destructor chain that closes writers (a GraphExecutor unwinding an
  /// on_init failure, for one) would park until the reader drains.
  /// Draining/discarding such readers before closing the writers that feed
  /// them still keeps teardown prompt.
  ///
  /// Known bounded hazard left: for that whole <=1 s retry window the local
  /// delivery thread holds the writer entity (pin + `e->m_mutex`) AND that
  /// writer's `rdary_lock`, so a teardown that closes the writer or detaches
  /// the reader can be delayed by up to about a second -- bounded, no longer
  /// a deadlock.  CycloneDDS' remote path drops those locks on every retry;
  /// its local path does not.  That is upstream behaviour; rcllite ships no
  /// patch for it.
  ///
  /// Decision (issue #50): a CycloneDDS patch was evaluated -- make the local
  /// delivery-failure callback release the locks like the remote one and
  /// return `TRY_AGAIN`.  Isolated runs showed the patch alone does NOT
  /// unblock teardown: the first blocker is the writer entity lock held
  /// during `dds_writecdr` (teardown parks in `dds_delete_impl_pinned` on
  /// `e->m_mutex` and never reaches `dds_writer_close` /
  /// `local_reader_ary_setinvalid`), while the 1 s cap alone does.  The patch
  /// is therefore not kept -- it would restart the whole fastpath on every
  /// rejected delivery, and a permanent patch on a pinned dependency is
  /// maintenance cost.
  QoS& refuse_when_full(size_t n) {
    // KeepAll is what makes the rhc enforce max_samples instead of
    // overwriting (depth only exists for KeepLast).
    history = History::KeepAll;
    max_samples = n;
    return *this;
  }
  /// Block when the in-flight window is full, without a deadline.
  QoS& wait_forever() {
    wait = Wait::Forever;
    return *this;
  }
  /// Block when the in-flight window is full, at most `timeout` per publish.
  QoS& wait_for(std::chrono::nanoseconds timeout) {
    wait = Wait::Timeout;
    wait_timeout = timeout;
    return *this;
  }

  /// rmw_qos_profile_default
  static QoS Default() { return QoS(); }
  /// rmw_qos_profile_sensor_data
  static QoS SensorData() { return QoS().set_best_effort().keep_last(5); }
  /// rmw_qos_profile_parameters (parameter services)
  static QoS Parameters() { return QoS().keep_last(10); }
  /// rmw_qos_profile_parameter_events
  static QoS ParameterEvents() { return QoS().set_transient_local().keep_last(1000); }
  /// rmw_qos_profile_services_default
  static QoS Services() { return QoS().keep_last(10); }
};

}  // namespace rcl

#endif  // RCLLITE_QOS_HPP_
