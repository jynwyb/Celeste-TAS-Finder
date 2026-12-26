#pragma once
#include "route_score.hpp"

namespace route {
// Keep Finder's aligned beam near a viable rejoin, but rank the weighted-A*
// queue by route progress, momentum and resources. Guide already includes
// terrain, a four-frame motion preview and reference velocity matching.
struct AceGuide : Guide {
    using Guide::Guide;
    // A bounded label cache is deliberately advisory: moving platforms and
    // input buffers mean similar positions cannot justify hard pruning.
    struct Label {
        uint64_t cell;
        int time;
        float remaining, stamina;
    };
    std::vector<Label> labels = std::vector<Label>(8192);

    Estimate operator()(const Node &n) {
        Estimate e = Guide::operator()(n);
        const auto &s = n.s;
        const int last = int(ref.size()) - 1;
        const int t = std::clamp(s.igt + lead, 0, last);
        const auto &aim = ref[std::min(last, t + 12)];
        // Look at the local turn, not the room exit across a solid wall.
        float dx = float(aim.px - x(s)), dy = float(aim.py - y(s));
        float projection = (dx * carry(s) + dy * s.vy) / std::sqrt(16.f + dx * dx + dy * dy);
        float credit = std::clamp(projection * (projection >= 0 ? .012f : .016f), -4.f, 4.f);
        // A spent dash is cheap near a refill surface. Never veto a dash or
        // force a faster but unjoinable exit by pruning on this estimate.
        float cost = (!s.dashes && !s.og && ref[t].d > 0 ? 2.5f : 0.f) +
                     .009f * std::max(0.f, 55.f - s.stam) - credit;
        float fade = std::min(1.f, (last - t) / 12.f);
        e.remaining = std::max(0.f, e.remaining + fade * cost);
        e.align += .12f * fade * cost;
        auto &old = labels[e.cell & (labels.size() - 1)];
        if (old.cell == e.cell && old.time <= s.igt && old.remaining <= e.remaining &&
            old.stamina >= s.stam) {
            e.remaining += .75f * fade;
        } else if (old.cell != e.cell || s.igt + e.remaining <= old.time + old.remaining) {
            old = {e.cell, s.igt, e.remaining, s.stam};
        }
        // Split contact and stamina bands in the beam crowding penalty.
        // Exact state + IGT remains the duplicate key.
        e.cell = mix(e.cell, uint64_t(s.stam >= 20.f) | (uint64_t(s.grace > 0 && !s.og) << 1) |
                                 (uint64_t(projection > 120.f) << 2));
        return e;
    }
};
} // namespace route
