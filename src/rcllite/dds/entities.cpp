// Copyright 2026 rcllite contributors
// Licensed under the Apache License, Version 2.0
#include "rcllite/dds/entities.hpp"

#include <chrono>
#include <cstdlib>
#include <memory>
#include <mutex>
#include <sstream>
#include <thread>
#include <utility>
#include <vector>

#include "rcllite/dds/raw_serdata.hpp"
#include "rcllite/dispatch_context.hpp"
#include "rcllite/exception.hpp"
#include "rcllite/logging.hpp"

namespace rcl {
namespace dds {

namespace {
std::once_flag g_ctx_once;
Context* g_ctx = nullptr;

// Heap-allocated so no global std::string ever runs a static constructor.
struct DdsConfigOverrides {
  std::optional<uint32_t> domain_id;
  std::string config_xml;
};
std::mutex g_cfg_mtx;
std::unique_ptr<DdsConfigOverrides> g_cfg;

uint32_t env_domain_id() {
  const char* env = std::getenv("ROS_DOMAIN_ID");
  if (env == nullptr || *env == '\0') {
    return 0;
  }
  const long v = std::strtol(env, nullptr, 10);
  if (v < 0 || v > 232) {
    return 0;
  }
  return static_cast<uint32_t>(v);
}

bool env_localhost_only() {
  const char* env = std::getenv("ROS_LOCALHOST_ONLY");
  return env != nullptr && (std::string(env) == "1" || std::string(env) == "true");
}

dds_qos_t* base_dds_qos() {
  dds_qos_t* q = dds_create_qos();
  if (q == nullptr) {
    throw Error(vila::InternalError("dds_create_qos failed"));
  }
  return q;
}

}  // namespace

Context& Context::instance() {
  std::call_once(g_ctx_once, [] { g_ctx = new Context(); });
  return *g_ctx;
}

void Context::shutdown() {
  // The CycloneDDS domain tears down automatically when the process exits;
  // rcllite keeps no extra state here.
}

void Context::configure(const std::optional<uint32_t>& domain_id,
                        const std::string& config_xml) {
  std::lock_guard<std::mutex> lock(g_cfg_mtx);
  if (g_ctx != nullptr) {
    throw Error(vila::InvalidArguments(
        "Context::configure must run before the first node creates the context"));
  }
  g_cfg =
      std::make_unique<DdsConfigOverrides>(DdsConfigOverrides{domain_id, config_xml});
}

Context::Context()
    : domain_id_(env_domain_id()), localhost_only_(env_localhost_only()) {
  std::lock_guard<std::mutex> lock(g_cfg_mtx);
  if (g_cfg != nullptr) {
    if (g_cfg->domain_id.has_value()) {
      domain_id_ = *g_cfg->domain_id;
    }
    config_xml_ = g_cfg->config_xml;
  }
}

std::string default_config_xml(bool localhost_only) {
  // When the user provided CYCLONEDDS_URI we leave everything to it;
  // otherwise constrain discovery to localhost when ROS_LOCALHOST_ONLY=1,
  // using the same recipe rmw_cyclonedds applies for its localhost mode.
  if (std::getenv("CYCLONEDDS_URI") != nullptr) {
    return std::string();
  }
  if (!localhost_only) {
    return std::string();
  }
  return "<CycloneDDS><Domain>"
         "<General><AllowMulticast>false</AllowMulticast></General>"
         "<Discovery>"
         "<ParticipantIndex>auto</ParticipantIndex>"
         "<MaxAutoParticipantIndex>32</MaxAutoParticipantIndex>"
         "<Peers><Peer address=\"localhost\"/></Peers>"
         "</Discovery></Domain></CycloneDDS>";
}

std::string tcp_config_xml(uint16_t port, const std::vector<std::string>& peers,
                           const std::string& interface) {
  std::string xml =
      "<CycloneDDS xmlns=\"https://cdds.io/config\"><Domain>"
      "<General><Transport>tcp</Transport><AllowMulticast>false</AllowMulticast>";
  if (!interface.empty()) {
    xml += "<Interfaces><NetworkInterface address=\"" + interface + "\"/></Interfaces>";
  }
  xml +=
      "</General>"
      "<Discovery><ParticipantIndex>auto</ParticipantIndex><Peers>";
  for (const auto& peer : peers) {
    xml += "<Peer Address=\"" + peer + "\"/>";
  }
  if (peers.empty()) {
    // An empty <Peers> element reads as "unconfigured" to CycloneDDS: it
    // then falls back to dialing localhost well-known SPDP ports
    // (MaxAutoParticipantIndex of them), and over TCP those dead dials
    // serially stall the transmit thread for seconds each, starving SPDP
    // responses and SEDP to peers that dialed in — a pure acceptor never
    // completes discovery.  Dialing our own listener — alive by
    // construction — suppresses the fallback.  The listener binds
    // INADDR_ANY, so loopback reaches it even when `interface` pins a LAN
    // address.
    xml += "<Peer Address=\"" + (interface.empty() ? "127.0.0.1" : interface) + ":" +
           std::to_string(port) + "\"/>";
  }
  xml +=
      "</Peers></Discovery>"
      "<TCP><Port>" +
      std::to_string(port) +
      "</Port><NoDelay>true</NoDelay>"
      "<AlwaysUsePeeraddrForUnicast>true</AlwaysUsePeeraddrForUnicast></TCP>"
      "</Domain></CycloneDDS>";
  return xml;
}

dds_qos_t* make_dds_qos(const QoS& qos) {
  dds_qos_t* q = base_dds_qos();
  const dds_duration_t inf = DDS_INFINITY;
  // Bounded on purpose (CycloneDDS' own default is 100 ms): a delivery
  // rejected by a full reader is retried inside dds_write, and that call
  // holds the writer entity's mutex -- an unbounded wait would keep
  // dds_delete (and with it any teardown closing writers) parked forever.
  // After the cap the write fails and the sample is dropped instead.
  const dds_duration_t max_blocking_time = DDS_MSECS(1000);
  dds_qset_history(q,
                   qos.history == QoS::History::KeepAll ? DDS_HISTORY_KEEP_ALL
                                                        : DDS_HISTORY_KEEP_LAST,
                   static_cast<int32_t>(qos.depth));
  dds_qset_reliability(q,
                       qos.reliability == QoS::Reliability::Reliable
                           ? DDS_RELIABILITY_RELIABLE
                           : DDS_RELIABILITY_BEST_EFFORT,
                       max_blocking_time);
  dds_qset_durability(q, qos.durability == QoS::Durability::TransientLocal
                             ? DDS_DURABILITY_TRANSIENT_LOCAL
                             : DDS_DURABILITY_VOLATILE);
  dds_qset_deadline(q, inf);
  if (qos.max_samples > 0) {
    // Bounded reader history: once full the reader rejects (does not ack)
    // new samples, so a reliable writer retransmits and its wait stalls.
    dds_qset_resource_limits(q, static_cast<int32_t>(qos.max_samples),
                             DDS_LENGTH_UNLIMITED, DDS_LENGTH_UNLIMITED);
  }
  return q;
}

Participant::Participant(uint32_t domain_id, const std::string& enclave) {
  // Compose the domain configuration exactly like rmw_cyclonedds does:
  // an optional localhost fragment, then any configure() fragment (e.g. a
  // TCP topology), then the user's CYCLONEDDS_URI (which CycloneDDS does NOT
  // pick up on its own when a non-NULL config is passed, and which we must
  // pass explicitly because we always call dds_create_domain).  Fragments are
  // comma-separated; later fragments override earlier ones, so an explicit
  // CYCLONEDDS_URI always wins.
  std::string cfg = default_config_xml(Context::instance().localhost_only());
  const std::string& extra = Context::instance().config_xml();
  if (!extra.empty()) {
    if (!cfg.empty()) {
      cfg += ',';
    }
    cfg += extra;
  }
  if (const char* env = std::getenv("CYCLONEDDS_URI")) {
    if (!cfg.empty()) {
      cfg += ',';
    }
    cfg += env;
  }
  const char* cfg_ptr = cfg.empty() ? nullptr : cfg.c_str();
  const dds_entity_t dom =
      dds_create_domain(static_cast<dds_domainid_t>(domain_id), cfg_ptr);
  if (dom < 0 && dom != DDS_RETCODE_PRECONDITION_NOT_MET) {
    throw Error(vila::InternalError("dds_create_domain failed: {}", dom));
  }

  dds_qos_t* qos = base_dds_qos();
  const std::string user_data = "enclave=" + enclave + ";";
  dds_qset_userdata(qos, user_data.c_str(), user_data.size());

  pp_ = dds_create_participant(static_cast<dds_domainid_t>(domain_id), qos, nullptr);
  dds_delete_qos(qos);
  if (pp_ < 0) {
    throw Error(vila::InternalError("dds_create_participant failed: {}", pp_));
  }
  pub_ = dds_create_publisher(pp_, nullptr, nullptr);
  sub_ = dds_create_subscriber(pp_, nullptr, nullptr);
  if (pub_ < 0 || sub_ < 0) {
    throw Error(vila::InternalError("failed to create pub/sub entities"));
  }
}

Participant::~Participant() {
  if (pp_ >= 0) {
    dds_delete(pp_);
  }
}

struct Writer::Impl {
  std::string topic;  // DDS name, for diagnostics
  dds_entity_t wr = DDS_RETCODE_ERROR;
  struct ddsi_sertype* sertype = nullptr;  // owned by the topic
  // Flow control; all unused when QoS::Wait == None.
  size_t depth = 0;
  size_t pending = 0;  // samples written since the last ack barrier
  QoS::Wait wait = QoS::Wait::None;
  std::chrono::nanoseconds wait_timeout{0};
  bool warned_timeout = false;
  std::mutex wait_mtx;

  ~Impl() {
    if (wr >= 0) {
      dds_delete(wr);
    }
  }
};

WriteStatus Writer::write_payload(Impl& w, const uint8_t* payload, size_t size) {
  // Flow control: a full window blocks until acked; the lock keeps it exact.
  std::unique_lock<std::mutex> lock(w.wait_mtx, std::defer_lock);
  if (w.wait != QoS::Wait::None) {
    lock.lock();
    if (w.pending >= w.depth) {
      const dds_duration_t timeout =
          w.wait == QoS::Wait::Forever
              ? DDS_INFINITY
              : static_cast<dds_duration_t>(w.wait_timeout.count());
      const dds_return_t rc = dds_wait_for_acks(w.wr, timeout);
      if (rc == DDS_RETCODE_TIMEOUT) {
        if (!w.warned_timeout) {
          w.warned_timeout = true;
          RCLLITE_LOGW(
              "{}: wait timed out after {} ms; sample not written (downstream "
              "stalled?)",
              w.topic,
              std::chrono::duration<double, std::milli>(w.wait_timeout).count());
        }
        return WriteStatus::TimedOut;
      }
      if (rc < 0) {
        return WriteStatus::Failed;
      }
      w.warned_timeout = false;
      w.pending = 0;
    }
  }

  struct ddsi_serdata* d = raw_serdata_from_blob(w.sertype, payload, size);
  if (d == nullptr) {
    return WriteStatus::Failed;
  }
  // Ownership contract: dds_writecdr consumes one reference on all paths
  // through the write implementation (see dds_writecdr_impl_common in
  // CycloneDDS); the early validation failures it can return without
  // consuming cannot occur for our writers (valid handle, no content
  // filters).  Do NOT unref on failure — that would double-free.
  if (dds_writecdr(w.wr, d) != DDS_RETCODE_OK) {
    return WriteStatus::Failed;
  }
  if (w.wait != QoS::Wait::None) {
    ++w.pending;
  }
  return WriteStatus::Ok;
}

Writer::Writer(dds_entity_t participant, dds_entity_t dds_publisher,
               const std::string& topic, const std::string& type_name, const QoS& qos)
    : impl_(std::make_shared<Impl>()) {
  Impl& w = *impl_;
  w.topic = topic;
  if (qos.max_samples > 0) {
    throw Error(vila::InvalidArguments(
        "max_samples/refuse_when_full is reader-only (topic {})", topic));
  }
  if (qos.wait != QoS::Wait::None) {
    // Acks need a reliable keep-last writer; anything else cannot wait.
    if (qos.reliability != QoS::Reliability::Reliable ||
        qos.history != QoS::History::KeepLast || qos.depth == 0) {
      throw Error(vila::InvalidArguments(
          "wait needs a reliable keep-last writer with depth > 0 (topic {})", topic));
    }
    w.wait = qos.wait;
    w.wait_timeout = qos.wait_timeout;
    w.depth = qos.depth;
  }
  w.sertype = create_raw_sertype(type_name.c_str());
  if (w.sertype == nullptr) {
    throw Error(vila::InternalError("failed to create sertype for {}", type_name));
  }
  dds_qos_t* q = make_dds_qos(qos);
  const dds_entity_t tp = dds_create_topic_sertype(
      participant, topic.c_str(), &w.sertype, nullptr, nullptr, nullptr);
  if (tp < 0) {
    dds_delete_qos(q);
    throw Error(vila::InternalError("dds_create_topic_sertype failed for {}", topic));
  }
  w.wr = dds_create_writer(dds_publisher, tp, q, nullptr);
  dds_delete_qos(q);
  if (w.wr < 0) {
    throw Error(vila::InternalError("dds_create_writer failed for {}", topic));
  }
}

Writer::~Writer() = default;

WriteStatus Writer::write(const uint8_t* payload, size_t size) {
  if (detail::in_executor_dispatch()) {
    std::shared_ptr<Impl> w = impl_;
    detail::DeferredPayload copy = detail::copy_deferred_payload(payload, size);
    detail::post_deferred_write(
        std::move(copy), [w = std::move(w)](const uint8_t* data, size_t len) {
          const WriteStatus status = write_payload(*w, data, len);
          if (status == WriteStatus::Failed) {
            RCLLITE_LOGE("deferred publish failed on {}", w->topic);
          } else if (status == WriteStatus::TimedOut) {
            RCLLITE_LOGW("deferred publish timed out on {}", w->topic);
          }
        });
    return WriteStatus::Ok;
  }
  return write_payload(*impl_, payload, size);
}

WriteStatus Writer::write_direct(const uint8_t* payload, size_t size) {
  return write_payload(*impl_, payload, size);
}

size_t Writer::reader_count() const {
  dds_publication_matched_status_t st;
  if (dds_get_publication_matched_status(impl_->wr, &st) < 0) {
    return 0;
  }
  return static_cast<size_t>(st.current_count);
}

Reader::Reader(dds_entity_t participant, dds_entity_t dds_subscriber,
               const std::string& topic, const std::string& type_name, const QoS& qos) {
  struct ddsi_sertype* st = create_raw_sertype(type_name.c_str());
  if (st == nullptr) {
    throw Error(vila::InternalError("failed to create sertype for {}", type_name));
  }
  dds_qos_t* q = make_dds_qos(qos);
  const dds_entity_t tp = dds_create_topic_sertype(participant, topic.c_str(), &st,
                                                   nullptr, nullptr, nullptr);
  if (tp < 0) {
    dds_delete_qos(q);
    throw Error(vila::InternalError("dds_create_topic_sertype failed for {}", topic));
  }
  rd_ = dds_create_reader(dds_subscriber, tp, q, nullptr);
  dds_delete_qos(q);
  if (rd_ < 0) {
    throw Error(vila::InternalError("dds_create_reader failed for {}", topic));
  }
  rc_ = dds_create_readcondition(rd_, DDS_ANY_STATE);
  if (rc_ < 0) {
    throw Error(vila::InternalError("dds_create_readcondition failed for {}", topic));
  }
}

Reader::~Reader() {
  if (rc_ >= 0) {
    dds_delete(rc_);
  }
  if (rd_ >= 0) {
    dds_delete(rd_);
  }
}

size_t Reader::writer_count() const {
  dds_subscription_matched_status_t st;
  if (dds_get_subscription_matched_status(rd_, &st) < 0) {
    return 0;
  }
  return static_cast<size_t>(st.current_count);
}

GuardCondition::GuardCondition() {
  gcond_ = dds_create_guardcondition(DDS_CYCLONEDDS_HANDLE);
  if (gcond_ < 0) {
    throw Error(vila::InternalError("dds_create_guardcondition failed"));
  }
}

GuardCondition::~GuardCondition() {
  if (gcond_ >= 0) {
    dds_delete(gcond_);
  }
}

void GuardCondition::trigger() { dds_set_guardcondition(gcond_, true); }

bool GuardCondition::take() {
  bool triggered = false;
  dds_take_guardcondition(gcond_, &triggered);
  return triggered;
}

}  // namespace dds
}  // namespace rcl
