#pragma once
#include "beam2.hpp"
#include <deque>
#include <type_traits>

namespace route {
using beam2::Node;
using lite::S;
using lite::World;

// A geometric exit and the corresponding entered event form one edge. The
// intervening input count can differ from its IGT cost (pauses, hit-stop).
struct RoomTransition {
    int side, neighbour, ticks;
    Keys inputs;

    bool accepts(const S &s) const {
        return s.exit == side && s.exitRoom == neighbour && !s.dead && !s.freeze && !s.hold &&
               (s.st == lite::NORMAL || s.st == lite::DASH || s.st == lite::CLIMB);
    }

    // Destination layout is active. Preserve the live player's momentum,
    // dash coroutine, jump and wall timers. Only room entities are seeded
    // from the calibrated entry, never the reference player's trajectory.
    bool enter(Node &n, const World &w, const Node &entry) const {
        auto &s = n.s;
        if (!accepts(s))
            return false;
        const auto &base = entry.s;
        n.entered = n.elapsed() + ticks;
        ++n.room;
        static_assert(std::is_standard_layout_v<S>);
        constexpr size_t start = offsetof(S, dead);
        std::memcpy(reinterpret_cast<char *>(&s) + start, reinterpret_cast<const char *>(&base) + start,
                    std::min(S::CP, sizeof(S)) - start);
        if (side == 1) s.x = std::max(s.x, int(w.bl) + 4);
        if (side == 2) s.x = std::min(s.x, int(w.br) - 5);
        // Vertical transitions have a room-specific landing plane. Retain
        // the actual horizontal coordinate, including on a late crossing.
        if (side == 3) s.y = std::min(s.y, base.y);
        if (side == 4) s.y = std::max(s.y, base.y);
        s.rx = s.ry = 0;
        s.vx = std::nearbyint(s.vx);
        s.vy = std::nearbyint(s.vy);
        s.grace = s.wsT = 0;
        s.chs = 0;
        s.stam = 110;
        s.dashes = base.dashes;
        if (!inputs.empty()) {
            n.pj = (kmask(inputs.back()) & (3 << 4)) != 0;
            s.jb = base.jb;
            s.xb = base.xb;
            s.zb = base.zb;
        }
        return s.x - 4 >= w.bl && s.x + 4 <= w.br && s.y >= w.bt && s.y <= w.playBottom() &&
               !lite::LSim(w).sol(s, s.x, s.y);
    }
};

// One calibrated track per room, in reference order. The last track belongs
// to fp's ordinary target window and supplies its existing rejoin checks.
struct Course {
    struct Section {
        const World &world;
        const std::vector<Node> &track;
        int start;
    };
    std::vector<Section> rooms;
    std::vector<RoomTransition> links;
    beam2::Lay layout{};
    int active = -1;
    int begin = 0, cut = 0;
    int last() const { return int(rooms.size()) - 1; }
    int relative(const Node &n) const { return n.elapsed() - rooms.back().start; }

    void select(int index) {
        if (index == active) return;
        lite::setCP(rooms[index].world);
        lite::DT = .0166667f;
        active = index;
    }
    void add(const World &w, const std::vector<Node> &track) {
        int t = rooms.empty() ? 0 : rooms.back().start + rooms.back().track.back().s.igt + links.back().ticks;
        rooms.push_back({w, track, t});
    }
    void init() {
        // Every live slot must open correctly even when the preceding slot
        // had a different set of moving entities. Keep just the union.
        std::vector<std::pair<size_t, size_t>> parts;
        for (int i = 0; i <= last(); ++i) {
            select(i);
            for (int j = 0; j < S::nsg; ++j)
                parts.emplace_back(j ? offsetof(Node, s) + S::sg[j][0] : 0, offsetof(Node, s) + S::sg[j][1]);
        }
        std::sort(parts.begin(), parts.end());
        layout = {};
        for (auto [a,b] : parts) layout.add(a, b);
    }
    bool cross(Node &n) {
        if (n.room >= last()) return false;
        const auto &link = links[n.room];
        select(n.room + 1);
        const auto &dest = rooms[n.room + 1];
        return link.enter(n, dest.world, dest.track.front());
    }
    bool calibrated() {
        bool ok = true;
        for (int i = 0; i < last() && ok; ++i) {
            select(i);
            Node n = rooms[i].track.back();
            n.room = i;
            n.entered = rooms[i].start;
            beam2::fixExit(n.s);
            const auto &b = rooms[i + 1].track.front().s;
            ok = cross(n) && n.entered == rooms[i + 1].start && n.s.x == b.x && n.s.y == b.y &&
                 n.s.vx == b.vx && n.s.vy == b.vy && n.s.st == b.st;
        }
        select(last());
        return ok;
    }
    bool replay(const Node &root, const std::vector<beam2::Act> &path, const Keys &plan, Keys &out, Node &n) {
        select(0);
        n = root;
        unsigned prev = cut ? kmask(plan[cut-1]) : 0;
        out.assign(plan.begin()+begin, plan.begin()+cut);
        for (auto a : path) {
            if (n.s.exit || n.s.dead) {
                select(last());
                return false;
            }
            beam2::emitKey(lite::LSim(rooms[n.room].world), n, a, prev, out);
            if (!n.s.exit) continue;
            beam2::fixExit(n.s);
            if (n.room == last()) continue;
            const auto &keys = links[n.room].inputs;
            if (!cross(n)) {
                select(last());
                return false;
            }
            out.insert(out.end(), keys.begin(), keys.end());
            if (!keys.empty()) prev = kmask(keys.back());
        }
        select(last());
        return n.room == last() && !n.s.dead;
    }
};
} // namespace route
