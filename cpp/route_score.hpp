#pragma once
#include "beam2.hpp"
#include <queue>
#include <limits>
#include <utility>
#include <cmath>
#include <algorithm>

namespace route {
using lite::S;
using lite::World;
using beam2::Node;
using beam2::mix;

// Scores are in approximate frames. They are ordering hints, never collision
// tests or lower bounds. Keep subpixels until subtracting large coordinates.
inline double x(const S &s) {
    return s.x + double(s.rx);
}
inline double y(const S &s) {
    return s.y + double(s.ry);
}
inline float carry(const S &s) {
    if (s.st == lite::DASH && s.coph < 3)
        return s.bdx;
    return s.wrT > 0 && std::abs(s.wr) > std::abs(s.vx) ? s.wr : s.vx;
}
inline bool pendingUltra(const S &s) {
    return s.ddy > 0 && s.ddx != 0;
}
inline float rise(const S &s) {
    float u = std::max(0.f, -s.vy);
    float hold = std::max(0.f, s.varT) * std::max(0.f, -s.varS);
    float z = u * u / 1800.f + hold;
    if (s.st == lite::DASH && s.ddy < 0)
        z = std::max(z, std::max(0.f, s.cow) * u);
    if (s.og || s.grace > 0)
        z = std::max(z, 26.f);
    if (s.dashes && s.dcd < .1f)
        z += 32.f;
    return std::min(z, 48.f);
}

// Reverse shortest paths on (8px tile, remaining ascent). Touching a wall,
// landing or passing a refill can restore height. Static hazards add a cost
// instead of blocking a tile: a duck, spinner phase or moving object may
// make even a marked tile passable. Large/unreachable regions use geometry.
class Travel {
    static constexpr int levels = 7;
    static constexpr float INF = 1e8f;
    int ox = 0, oy = 0, w = 0, h = 0;
    float tx = 0, ty = 0, run = 3.5f;
    std::vector<float> dist;
    struct Cell {
        bool block = false;
        unsigned char renew = 0;
        float risk = 0;
    };
    int pos(int i, int j) const { return j * w + i; }
    int grid(float x, float y) const {
        int i = int(std::floor((x - ox) / 8)), j = int(std::floor((y - oy) / 8));
        return i >= 0 && j >= 0 && i < w && j < h ? pos(i, j) : -1;
    }

public:
    explicit Travel(const World &W, const std::vector<Node> &ref, bool use) {
        const auto &end = ref.back().s;
        tx = x(end);
        ty = y(end);
        std::vector<float> speeds;
        for (const auto &n : ref)
            speeds.push_back(std::abs(carry(n.s)) / 60.f);
        auto q = speeds.begin() + speeds.size() * 3 / 4;
        std::nth_element(speeds.begin(), q, speeds.end());
        run = std::clamp(*q, 2.25f, 12.f);
        if (!use)
            return;
        ox = int(std::floor(W.bl / 8)) * 8;
        oy = int(std::floor(W.bt / 8)) * 8;
        w = int(std::ceil((W.br - ox) / 8));
        h = int(std::ceil((W.bb - oy) / 8));
        if (w <= 0 || h <= 0 || int64_t(w) * h > 250000) {
            w = h = 0;
            return;
        }
        std::vector<Cell> c(w * h);
        for (int j = 0; j < h; j++)
            for (int i = 0; i < w; i++) {
                int a = ox + 8 * i, b = oy + 8 * j;
                auto &z = c[pos(i, j)];
                z.block = W.tile(a + 1, b + 1, a + 7, b + 7);
                if (W.tile(a + 1, b + 8, a + 7, b + 10))
                    z.renew = 6;
                else if (W.tile(a - 1, b + 1, a, b + 7) || W.tile(a + 8, b + 1, a + 9, b + 7))
                    z.renew = 3;
            }
        for (auto [a, b] : W.refills) {
            int k = grid(a, b);
            if (k >= 0)
                c[k].renew = 6;
        }
        for (const auto &p : W.springs) {
            int k = grid(p.x, p.y - 3);
            if (k >= 0)
                c[k].renew = 6;
        }
        for (auto [a, b] : W.spin)
            for (int i : {-4, 4})
                for (int j : {-4, 4}) {
                    int k = grid(a + i, b + j);
                    if (k >= 0)
                        c[k].risk = 3.f;
                }
        for (const auto &p : W.spikes) {
            const auto &r = p.r;
            for (int j = 0; j < r.h; j += 8)
                for (int i = 0; i < r.w; i += 8) {
                    int k = grid(r.x + i + .5f, r.y + j + .5f);
                    if (k >= 0)
                        c[k].risk = 3.f;
                }
        }
        using P = std::pair<float, int>;
        std::priority_queue<P, std::vector<P>, std::greater<P>> queue;
        dist.assign(size_t(w) * h * levels, INF);
        auto push = [&](int cell, int layer, float d) {
            int k = cell * levels + layer;
            if (d < dist[k]) {
                dist[k] = d;
                queue.emplace(d, k);
            }
        };
        // The endpoint may already have crossed the room boundary.
        int goal = grid(std::clamp(tx, float(ox), float(ox + 8 * w - 1)),
                        std::clamp(ty - .5f, float(oy), float(oy + 8 * h - 1)));
        if (goal < 0) {
            dist.clear();
            return;
        }
        c[goal].block = false;
        for (int k = 0; k < levels; k++)
            push(goal, k, 0);
        while (!queue.empty()) {
            auto [time, id] = queue.top();
            queue.pop();
            if (time > dist[id])
                continue;
            int p = id / levels, l = id % levels, px = p % w, py = p / w;
            if (l + 1 < levels)
                push(p, l + 1, time);  // a larger reserve can also follow this path
            if (l && l <= c[p].renew)
                push(p, 0, time + .35f);
            for (int dy = -1; dy <= 1; dy++)
                for (int dx = -1; dx <= 1; dx++) {
                    int i = px - dx, j = py - dy;
                    if ((dx == 0 && dy == 0) || i < 0 || j < 0 || i >= w || j >= h)
                        continue;
                    int r = pos(i, j);
                    if (c[r].block)
                        continue;
                    int from = l + (dy < 0);
                    if (from >= levels || (dy > 0 && l))
                        continue;
                    float step = std::max(dx ? 8.f / run : 0.f, dy < 0   ? 8.f / (from >= 4 ? 3.7f : 2.15f)
                                                                : dy > 0 ? 2.5f
                                                                         : 0.f);
                    if (dx && dy && (c[pos(i, py)].block || c[pos(px, j)].block))
                        step += .75f;
                    push(r, from, time + step + c[p].risk);
                }
        }
        // Interpolate over a fixed set of neighbours. Skipping cells with
        // insufficient reserve would sometimes reward a *smaller* ascent.
        // Use a soft cost for missing height, keeping fully unreachable cells
        // out of the interpolation for all seven layers.
        for (size_t i = 0; i < dist.size(); i += levels)
            for (int l = levels - 2; l >= 0; --l)
                if (dist[i + l] >= INF && dist[i + l + 1] < INF)
                    dist[i + l] = dist[i + l + 1] + 3.f;
    }
    float operator()(float a, float b, float up) const {
        float direct = std::max(std::abs(a - tx) / run, std::abs(b - ty) / (b > ty ? 2.65f : 3.6f));
        if (dist.empty())
            return direct;
        float fx = (a - ox - 4) * .125f, fy = (b - oy - 7) * .125f;
        int i = int(std::floor(fx)), j = int(std::floor(fy));
        int k = std::clamp(int(up * .125f), 0, levels - 2);
        float f = std::clamp(up * .125f - k, 0.f, 1.f);
        float sum = 0, mass = 0;
        for (int q = 0; q < 2; q++)
            for (int t = 0; t < 2; t++) {
                int col = i + q, row = j + t;
                if (col < 0 || row < 0 || col >= w || row >= h)
                    continue;
                auto ptr = dist.data() + pos(col, row) * levels + k;
                if (ptr[0] >= INF)
                    continue;
                float wgt = (q ? fx - i : 1 - (fx - i)) * (t ? fy - j : 1 - (fy - j));
                sum += wgt * (ptr[0] + (ptr[1] - ptr[0]) * f);
                mass += wgt;
            }
        // A missing layer should not look like a free shortcut through a wall.
        return mass > .05f ? sum / mass : direct + 8.f;
    }
    size_t bytes() const { return dist.size() * sizeof(float); }
};

struct Estimate {
    float align, remaining;
    uint64_t cell;
};

// Different views of one candidate. The beam needs rejoin precision. The
// priority queue also values routes reaching the last contact by another way.
struct Guide {
    struct Ref {
        double px, py;
        float vx, vy, dx, dy;
        int d, st;
        bool ultra;
    };
    std::vector<Ref> ref;
    Travel travel;
    int lead;
    float routeShare;
    float shift[4]{};
    Guide(const World &w, const std::vector<Node> &track, int advance, float share, double seed = 0)
        : travel(w, track, share > 0), lead(advance), routeShare(share) {
        // Match Finder's seed convention: change bin boundaries, not physics.
        for (int j = 0; j < 4; j++) {
            double phase = seed * (.6180339887 + .1371 * j);
            shift[j] = float(phase - std::floor(phase));
        }
        ref.reserve(track.size());
        for (auto &n : track) {
            auto &s = n.s;
            float vx = carry(s), vy = s.vy;
            ref.push_back({x(s), y(s), vx, vy, std::max(1.5f, std::abs(vx) / 60), std::max(1.5f, std::abs(vy) / 60),
                           s.dashes, s.st, pendingUltra(s)});
        }
    }
    Estimate operator()(const Node &n) const {
        const auto &s = n.s;
        int last = int(ref.size()) - 1, t = std::clamp(s.igt + lead, 0, last);
        float vx = carry(s), vy = s.vy;
        double px = x(s), py = y(s);
        // A trajectory can already be multiple inputs ahead, or deliberately
        // behind on a setup. No time-aligned box is a hard boundary.
        float loss = 1e8f, fit = 0;
        for (int dt : {0, 1, 3, -2, 6, -6, 11, 19, 31}) {
            int k = t + dt;
            if (k < 0 || k > last)
                continue;
            const auto &z = ref[k];
            float dx = px - z.px, dy = py - z.py, du = vx - z.vx, dv = vy - z.vy;
            float pos = std::abs(dx) / z.dx + std::abs(dy) / z.dy;
            float vel = std::min(12.f, std::abs(du) * .019f + std::abs(dv) * .013f);
            float project = std::abs(dx + du * .075f) / z.dx + std::abs(dy + dv * .075f) / z.dy;
            float r = .72f * pos + .28f * project + vel + 2.f * std::max(0, z.d - s.dashes) + .9f * (s.st != z.st) +
                      1.8f * (z.ultra && !pendingUltra(s));
            float p = r + .18f * std::abs(dt);
            if (!dt)
                fit = p;
            if (p < loss)
                loss = p;
        }
        const auto &at = ref[t];
        float towards = ((px - at.px) * at.vx + (py - at.py) * at.vy) / (60 * (at.dx * at.dx + at.dy * at.dy));
        float follow = std::max(0.f, float(last - t) + .46f * loss - .65f * std::clamp(towards, -8.f, 12.f));
        float d = follow;
        if (routeShare > 0) {
            float up = rise(s), u = travel(float(px), float(py), up);
            float peek =
                travel(float(px) + vx * .067f, float(py) + vy * .067f, std::max(0.f, up + std::min(0.f, vy * .067f)));
            float gain = std::clamp(u - peek, -5.f, 6.f);
            // Slow down close to a contact where the retained dash direction
            // or an exit speed matters more than reaching the tile first.
            float goal = std::max(0.f, u - .63f * gain - .85f * s.dashes);
            float blend = routeShare * std::clamp(float(last - t) / 14.f, .15f, 1.f);
            d = (1 - blend) * follow + blend * goal;
        }
        uint64_t bin = mix(17, uint32_t(int(std::floor(px / 3 + shift[0]))));
        bin = mix(bin, uint32_t(int(std::floor(py / 3 + shift[1]))));
        bin = mix(bin, uint32_t(int(std::floor(vx / 30 + shift[2]))));
        bin = mix(bin, uint32_t(int(std::floor(vy / 30 + shift[3]))));
        bin = mix(bin, (uint64_t(s.st + 32) << 20) | (uint64_t(s.dashes) << 16) | (uint64_t(s.duck) << 14) |
                           (uint64_t(s.og) << 12) | (uint64_t(s.wrT > 0) << 10) | (uint64_t(s.varT > 0) << 9) |
                           (uint64_t(s.datk > 0) << 8) | (uint64_t(s.jb > 0) << 7) | (uint64_t(n.pj) << 6) |
                           (uint64_t(s.ddx > 0) << 4) | (uint64_t(s.ddx < 0) << 3) | (uint64_t(s.ddy > 0) << 2) |
                           (uint64_t(s.ddy < 0) << 1) | (s.grace > 0));
        return {.48f * fit + .52f * loss - .32f * std::clamp(towards, -4.f, 6.f), d, bin};
    }
};
}  // namespace route
