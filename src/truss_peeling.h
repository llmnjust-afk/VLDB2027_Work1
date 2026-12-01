#pragma once
#include "graph.h"
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace truss_peeling {

inline uint64_t pack_mates(uint32_t first, uint32_t second) {
  return (uint64_t(std::min(first, second)) << 32) | std::max(first, second);
}

// Initially isolated edges have label 2. Each live edge's count and signature
// describe the same residual triangles, and the queue contains all support-one
// edges. Every such triangle has all three edges in the peeling region.
inline void prune_to_four_truss(std::vector<uint32_t>& support,
                                std::vector<uint64_t>& triangle_xor,
                                std::vector<uint8_t>& alive,
                                std::vector<uint32_t>& tau,
                                std::vector<uint32_t>& queue) {
  for (std::size_t i = 0; i < queue.size(); ++i) {
    const uint32_t edge = queue[i];
    alive[edge] = 0;
    tau[edge] = 3;
    if (support[edge] == 0) continue;  // Its last triangle was already removed.
    const uint64_t signature = triangle_xor[edge];
    const uint32_t mate1 = uint32_t(signature >> 32), mate2 = uint32_t(signature);
    const auto remove_triangle = [&](uint32_t mate, uint32_t other) {
      triangle_xor[mate] ^= pack_mates(edge, other);
      if (--support[mate] == 1) queue.push_back(mate);
    };
    remove_triangle(mate1, mate2);
    remove_triangle(mate2, mate1);
  }
}

// A candidate is current only when its bucket still equals its key. Both the
// full graph and a triangle-closed region have no live mates outside the peel.
inline void peel_buckets(const DynGraph& g, StampSet& stamp,
                         std::vector<std::vector<uint32_t>>& buckets,
                         std::vector<uint32_t>& support, std::vector<uint8_t>& alive,
                         std::vector<uint32_t>& tau) {
  for (uint32_t level = 0; level < buckets.size(); ++level) {
    auto& bucket = buckets[level];
    for (std::size_t i = 0; i < bucket.size(); ++i) {
      const uint32_t edge = bucket[i];
      if (!alive[edge] || support[edge] != level) continue;
      tau[edge] = level + 2;
      alive[edge] = 0;
      g.common_neighbors(g.eu[edge], g.ev[edge], stamp,
                         [&](uint32_t, uint32_t first, uint32_t second) {
        if (!alive[first] || !alive[second]) return;
        if (support[first] > level) buckets[--support[first]].push_back(first);
        if (support[second] > level) buckets[--support[second]].push_back(second);
      });
    }
  }
}

}  // namespace truss_peeling
