#pragma once
#include "graph.h"
#include "common.h"
#include "truss_peeling.h"

struct StaticTruss {
  std::vector<uint32_t> tau;
  std::vector<uint32_t> sup;
};

struct StaticTrussPhases {
  double recount_s = 0;
  double peel_s = 0;
};

struct StaticPeelScans {
  uint64_t certified_edges = 0;
  uint64_t scanned_edges = 0;
  uint64_t scan_degree_sum = 0;
};

namespace static_truss_detail {

// Both whole-graph controls use the same stamped neighbor enumeration. Each
// edge belongs to one worker, and only Pruned accumulates mate signatures.
template <bool Prune>
inline void count_supports_at(const DynGraph& g, uint32_t u, StampSet& st,
                              std::vector<uint32_t>& sup, std::vector<uint64_t>& triangle_xor) {
  if (g.adj[u].empty()) return;
  st.next_epoch();
  for (const auto& r : g.adj[u]) st.mark(r.nbr, r.eid);
  for (const auto& r : g.adj[u]) {
    if (g.eu[r.eid] != u) continue;
    uint32_t count = 0;
    uint64_t signature = 0;
    for (const auto& r2 : g.adj[r.nbr]) {
      if (!st.test(r2.nbr)) continue;
      ++count;
      if constexpr (Prune) signature ^= truss_peeling::pack_mates(st.marked_eid(r2.nbr), r2.eid);
    }
    sup[r.eid] = count;
    if constexpr (Prune) triangle_xor[r.eid] = signature;
  }
}

template <bool Prune>
inline void compute_supports(const DynGraph& g, std::vector<uint32_t>& sup,
                             std::vector<uint64_t>& triangle_xor,
                             std::vector<StampSet>& sts, uint32_t nthreads) {
  sup.assign(g.cap_edges, 0);
  if constexpr (Prune) triangle_xor.resize(g.cap_edges);
  if (nthreads == 1) {
    for (uint32_t u = 0; u < g.n; ++u) count_supports_at<Prune>(g, u, sts[0], sup, triangle_xor);
    return;
  }
  std::vector<std::thread> ths;
  std::atomic<uint64_t> job(0);
  auto worker = [&](uint32_t tid) {
    StampSet& st = sts[tid];
    for (;;) {
      uint64_t i = job.fetch_add(1);
      if (i >= g.n) break;
      count_supports_at<Prune>(g, static_cast<uint32_t>(i), st, sup, triangle_xor);
    }
  };
  for (uint32_t t = 1; t < nthreads; ++t) ths.emplace_back(worker, t);
  worker(0);
  for (auto& t : ths) t.join();
}

template <bool Prune>
inline StaticTruss static_truss(const DynGraph& g, uint32_t nthreads,
                               std::vector<StampSet>* stamp_pool, StaticTrussPhases* phases,
                               StaticPeelScans* scans) {
  PhaseClock clock(phases != nullptr);
  StaticTruss out;
  out.tau.assign(g.cap_edges, 0);
  uint32_t T = nthreads ? nthreads : 1;
  std::vector<StampSet> local;
  std::vector<StampSet>& sts = stamp_pool ? *stamp_pool : local;
  if (sts.size() < T) {
    sts.resize(T);
    for (auto& x : sts) x.init(g.n);
  }
  std::vector<uint32_t> sup;
  std::vector<uint64_t> triangle_xor;
  compute_supports<Prune>(g, sup, triangle_xor, sts, T);
  out.sup = sup;
  if (phases) phases->recount_s = clock.lap();

  std::vector<uint8_t> alive;
  if constexpr (Prune) {
    alive.resize(g.cap_edges);
    std::vector<uint32_t> queue;
    for (uint32_t e = 0; e < g.cap_edges; ++e) {
      if (!g.alive(e)) continue;
      if (!sup[e]) {
        out.tau[e] = 2;
        continue;
      }
      alive[e] = 1;
      if (sup[e] == 1) queue.push_back(e);
    }
    truss_peeling::prune_to_four_truss(sup, triangle_xor, alive, out.tau, queue);
  }
  const auto in_buckets = [&](uint32_t e) {
    if constexpr (Prune) return alive[e] != 0;
    else return g.alive(e);
  };
  uint32_t maxsup = 0;
  for (uint32_t e = 0; e < g.cap_edges; ++e)
    if (in_buckets(e) && sup[e] > maxsup) maxsup = sup[e];
  std::vector<std::vector<uint32_t>> buckets(maxsup + 1);
  for (uint32_t e = 0; e < g.cap_edges; ++e)
    if (in_buckets(e)) buckets[sup[e]].push_back(e);
  if (scans) {
    *scans = {};
    for (uint32_t e = 0; e < g.cap_edges; ++e) {
      if (!in_buckets(e)) continue;
      ++scans->scanned_edges;
      scans->scan_degree_sum += uint64_t(g.adj[g.eu[e]].size()) + g.adj[g.ev[e]].size();
    }
    scans->certified_edges = g.m - scans->scanned_edges;
  }
  if constexpr (!Prune) alive.assign(g.cap_edges, 1);

  truss_peeling::peel_buckets(g, sts[0], buckets, sup, alive, out.tau);
  if (phases) phases->peel_s = clock.lap();
  return out;
}

}  // namespace static_truss_detail

inline StaticTruss static_truss(const DynGraph& g, uint32_t nthreads = 1,
                                std::vector<StampSet>* stamp_pool = nullptr,
                                StaticTrussPhases* phases = nullptr, StaticPeelScans* scans = nullptr) {
  return static_truss_detail::static_truss<false>(g, nthreads, stamp_pool, phases, scans);
}

inline StaticTruss static_truss_pruned(const DynGraph& g, uint32_t nthreads,
                                       StaticTrussPhases* phases = nullptr,
                                       StaticPeelScans* scans = nullptr) {
  return static_truss_detail::static_truss<true>(g, nthreads, nullptr, phases, scans);
}
