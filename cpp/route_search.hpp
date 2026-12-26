#pragma once
#include "route_acebeam.hpp"
#include "route_rooms.hpp"
#include <cstdio>
#include <cstdint>
#include <cmath>
#include <cassert>

namespace route {
using beam2::Beam;
using beam2::Act;
using beam2::Cfg;
using beam2::Result;
using lite::LSim;

// All three planners call the backend's own apply(), including freeze and
// pause semantics. A budget ending halfway through a dash discards the edge.
struct Exhausted {};
struct Counter {
    const LSim &model;
    const World &W;
    mutable uint64_t calls;
    uint64_t limit;
    void step(S &s, const lite::In &in) const {
        if (calls == limit)
            throw Exhausted{};
        ++calls;
        model.step(s, in);
    }
};

struct Entry {
    uint64_t cell, serial;
    uint32_t slot, rec;
    int depth, time;
    float align, h, extra, priority;
    bool fromOpen;
    uint16_t room;
};
inline bool lessPriority(const Entry &a, const Entry &b) {
    return a.priority < b.priority || (a.priority == b.priority && a.serial < b.serial);
}
inline bool after(const Entry &a, const Entry &b) {
    return lessPriority(b, a);
}

// A live path has a single owner. Pinned join records never get reused.
struct Lineage {
    enum : uint8_t { viaOpen = 1, backToBeam = 2 };
    std::vector<uint8_t> flags;
    unsigned rescues = 0, rescueSeeds = 0;
    void link(uint32_t id, uint32_t parent, bool astar) {
        if (flags.size() <= id)
            flags.resize(size_t(id) + 1);
        flags[id] = flags[parent] | (astar ? viaOpen : 0);
    }
    template <class Joins>
    void report(int window, const Joins &joins, int emitted) const {
        int counts[3] = {};
        auto source = [&](int i) {
            uint8_t bits = flags[joins[i].rec];
            return (bits & backToBeam) ? 2 : (bits & viaOpen) ? 1 : 0;
        };
        for (int i = 0; i < emitted; i++)
            counts[source(i)]++;
        fprintf(stderr, "[lineage] {\"window\":%d,\"first_join\":%d,\"beam\":%d,\"open\":%d,\"returned\":%d}\n", window,
                emitted ? source(0) : -1, counts[0], counts[1], counts[2]);
    }
};

struct Visits {
    uint64_t tag = 0;
    unsigned n = 0;
};

// This is a bounded best-first queue, not an admissible shortest path proof.
// State pool and path ownership are shared with the ordinary Finder output.
template <class Read>
void run_acebeam(Result &R, Course &course, const std::vector<Node> &roots, const Cfg &c,
         int lead, int target, Read F, int window, const uint64_t &continuationSteps, Lineage &lineage) {
    constexpr int mode = 4;
    constexpr double share = .27;
    const float base = float(std::clamp(F("weight", 1.65), .1, 12.));
    const size_t memory = size_t(F("frontierMiB", 192) * 1048576.);
    struct RoomModel {
        LSim model;
        lite::Far far;
        bool wind;
        AceGuide guide;
        RoomModel(const Course::Section &r, int lead, double seed)
            : model(r.world), wind(beam2::windy(r.world)), guide(r.world, r.track, lead, .68, seed) {
            far.make(r.world);
            model.far = &far;
        }
    };
    std::deque<RoomModel> models;
    course.init();
    const int last = course.last();
    for (int i = 0; i <= last; ++i) {
        course.select(i);
        models.emplace_back(course.rooms[i], i == last ? lead : 0, F("seed", 0));
    }
    Beam &b = R.B;
    b.init(64, &course.layout);
    const size_t slots = std::max<size_t>(512, memory * 3 / 4 / (b.st + sizeof(Entry) + 64));
    const size_t maxWidth = std::max<size_t>(1, std::min<size_t>(c.width, slots / 20));
    const size_t poolLimit = slots / 3, openLimit = slots / 2;
    size_t hashSize = 4096;
    while (hashSize * 16 < memory / 10)
        hashSize *= 2;
    std::vector<uint64_t> seen(hashSize);
    std::vector<Visits> visits(hashSize / 4);
    // Capacity is based on the worst case (every tail differs), so enabling
    // compression alone never changes beam width, eviction or search order.
    const size_t capacity = slots + roots.size() + 8;
    b.tails.init(b.ly, capacity);
    b.mem.make(capacity * b.stride() + sizeof(Node));
    b.bk.roots(roots.size());
    lineage.flags.assign(roots.size(), 0);
    auto drop = [&](const Entry &e) {
        b.bk.rel(e.rec);
        b.release(e.slot);
    };

    uint64_t serial = 0, duplicates = 0, beamCalls = 0, openCalls = 0, beamExpanded = 0, openExpanded = 0, handoff = 0,
             recovered = 0, reweighted = 0, evicted = 0, first = 0, actions = 0;
    size_t peakOpen = 0, peakWave = 0;
    int depth = 0, stage = 0;
    bool stopped = false;
    float weight = base;
    struct { uint64_t calls, limit; } physics{0, uint64_t(F("steps", 2000000))};
    uint64_t crossings = 0;
    int reached = 0;
    std::vector<Entry> wave, next, open, batch;
    std::vector<Act> keys;
    auto scoreOpen = [&](Entry &e) {
        e.priority = e.time + weight * e.h + e.extra;
    };
    auto updateWeight = [&] {
        int phase = physics.calls * 3 / physics.limit;
        if (stage == phase || phase > 2)
            return;
        stage = phase;
        weight = base * (stage == 1 ? 1.55f : .72f);
        for (auto &v : open)
            scoreOpen(v);
        std::make_heap(open.begin(), open.end(), after);
        ++reweighted;
    };
    auto enqueue = [&](Entry e) {
        if (!e.fromOpen)
            ++handoff;
        auto &v = visits[e.cell & (visits.size() - 1)];
        if (v.tag != e.cell)
            v = {e.cell, 0};
        e.extra = std::min(12.f, .35f * std::sqrt(float(v.n++)));
        scoreOpen(e);
        open.push_back(e);
        std::push_heap(open.begin(), open.end(), after);
        peakOpen = std::max(peakOpen, open.size());
        if (open.size() >= openLimit) {
            size_t keep = openLimit * 2 / 3;
            std::nth_element(open.begin(), open.begin() + keep, open.end(), lessPriority);
            for (size_t i = keep; i < open.size(); i++)
                drop(open[i]);
            evicted += open.size() - keep;
            open.resize(keep);
            std::make_heap(open.begin(), open.end(), after);
        }
    };
    // A rank penalty gives a new velocity, resource or contact mode a chance
    // without throwing away all but one subpixel variation of a good state.
    auto select = [&](size_t width) {
        if (next.size() <= width)
            return;
        std::sort(next.begin(), next.end(), [](const Entry &a, const Entry &b) {
            if (a.cell != b.cell)
                return a.cell < b.cell;
            return a.align < b.align || (a.align == b.align && a.serial < b.serial);
        });
        size_t rank = 0;
        for (size_t j = 0; j < next.size(); j++) {
            rank = (j && next[j - 1].cell == next[j].cell) ? rank + 1 : 0;
            next[j].priority = next[j].align + std::min(32.f, .68f * std::sqrt(float(rank)) + .08f * rank);
        }
        std::nth_element(next.begin(), next.begin() + width, next.end(), lessPriority);
        for (size_t j = width; j < next.size(); j++)
            enqueue(next[j]);
        next.resize(width);
    };
    auto observe = [&](const std::vector<Entry> &list) {
        if (list.empty() || stopped)
            return;
        int deepest = 0;
        for (auto &e : list) {
            if (!e.depth || e.room != last)
                continue;
            deepest = std::max(deepest, e.depth);
            b.sl.push_back(e.slot);
            b.rc.push_back(e.rec);
        }
        if (b.empty())
            return;
        course.select(last);
        if (c.see)
            for (uint32_t j = 0; j < b.size(); j++)
                c.see(j, b[j]);
        if (c.hook)
            c.hook(deepest - 1, b);
        if (b.empty())
            stopped = true;
        b.clear();
    };
    auto makeEntry = [&](const Node &n, uint32_t rec, int d, bool astar) {
        auto &guide = models[n.room].guide;
        const auto &room = course.rooms[n.room];
        if (n.room == last) guide.lead = lead + n.entered - room.start;
        Estimate r = guide(n);
        if (last) {
            r.cell = mix(r.cell, n.room);
            r.align += .25f * (n.entered - room.start);
            if (n.room != last)
                r.remaining += course.rooms.back().start + course.rooms.back().track.back().s.igt
                             - room.start - room.track.back().s.igt;
        }
        auto k = b.get();
        b.store(k, n);
        depth = std::max(depth, d);
        return Entry{r.cell, ++serial, k, rec, d, n.elapsed(), r.align, r.remaining, 0, 0, astar, n.room};
    };

    // Lay copies entire cache lines, including tail padding. Roots in a
    // std::vector cannot be passed directly to pack() on AVX builds.
    beam2::Big scratch;
    Node *storage = Beam::mkN(scratch, 3);
    auto node = [&](int i) -> Node & {
        return *reinterpret_cast<Node *>(reinterpret_cast<char *>(storage) + i * Beam::full());
    };
    Node &parent = node(0), &child = node(1), &moved = node(2);
    auto expand = [&](const Entry &p, bool astar, int joining) {
        if (p.time >= target || p.depth >= c.T || stopped || physics.calls >= physics.limit)
            return;
        (astar ? openExpanded : beamExpanded)++;
        course.select(p.room);
        auto &model = models[p.room].model;
        const auto &W = model.W;
        b.load(parent, p.slot);
        if (W.skS || !W.dts.empty())
            model.setDT(parent.s);
        model.look(parent.s);
        if (beam2::paused(W, parent.s))
            keys.assign(1, beam2::mk(0, 0, 0, 0));
        else {
            const Node *src = &parent;
            if (models[p.room].wind || parent.s.chs) {
                b.ly.copy(&moved, &parent);
                beam2::preMove(model, moved.s);
                src = &moved;
            }
            beam2::gen(model, *src, keys, c.op);
            beam2::genMore(model, *src, keys, c.op);
        }
        Counter stepper{model, W, physics.calls, physics.limit};
        for (auto act : keys) {
            if (stepper.calls == stepper.limit)
                break;
            course.select(p.room);
            if (c.filt && !c.filt(parent, act))
                continue;
            b.ly.copy(&child, &parent);
            try {
                beam2::apply(stepper, child, act);
            } catch (const Exhausted &) {
                break;
            }
            actions++;
            if (child.s.dead || child.elapsed() > target)
                continue;
            if (child.s.exit) {
                beam2::fixExit(child.s);
                if (p.room == last) {
                    if (c.goal && c.goal(child) > 0 && int(R.goals.size()) < c.maxGoals) {
                        if (!first)
                            first = stepper.calls;
                        R.goals.push_back({p.depth, b.bk.pin(p.rec), act, R.keep(child)});
                    }
                    continue;
                }
                if (!course.cross(child) || child.elapsed() > target)
                    continue;
                ++crossings;
                reached = std::max(reached, int(child.room));
            }
            // The clock matters for moving entities. Overwriting a colliding
            // slot can cause a re-expansion, never a hash-index-only rejection.
            uint64_t sig = mix(beam2::exact(child), uint32_t(child.s.igt));
            if (last) sig = mix(sig, (uint64_t(child.room) << 32) | uint32_t(child.entered));
            auto &old = seen[sig & (hashSize - 1)];
            if (old == sig && sig) {
                duplicates++;
                continue;
            }
            old = sig;
            auto e = makeEntry(child, b.bk.mk(p.rec, act), p.depth + 1, astar);
            lineage.link(e.rec, p.rec, astar);
            if (!astar || e.depth == joining) {
                next.push_back(e);
                if (next.size() >= poolLimit)
                    select(maxWidth * 2);
            } else
                enqueue(e);
        }
        (astar ? openCalls : beamCalls) += stepper.calls - physics.calls;
        physics.calls = stepper.calls;
    };
    auto popOpen = [&] {
        std::pop_heap(open.begin(), open.end(), after);
        Entry e = open.back();
        open.pop_back();
        return e;
    };
    // A beam can run into a dead end hundreds of frames before the target.
    // Reseed it from a single depth of unexpanded open nodes. Never mix clock
    // offsets from different depths into the beam's layer counter. Other nodes
    // go back unchanged: neither visits nor path references are charged twice.
    lineage.rescues = lineage.rescueSeeds = 0;
    auto revive = [&](size_t width) {
        if (lineage.rescues >= 3 || stopped || open.empty() ||
            physics.calls >= physics.limit || beamCalls >= physics.limit * (1. - share))
            return;
        updateWeight();
        batch.clear();
        const auto count = std::min<size_t>(96, open.size());
        for (size_t i = 0; i < count; ++i) {
            auto e = popOpen();
            if (e.depth < c.T && e.time < target && next.size() < width &&
                (next.empty() || e.depth == next.front().depth)) {
                e.fromOpen = true;
                next.push_back(e);
            } else {
                batch.push_back(e);
            }
        }
        for (auto &e : batch) {
            open.push_back(e);
            std::push_heap(open.begin(), open.end(), after);
        }
        if (!next.empty()) {
            ++lineage.rescues;
            lineage.rescueSeeds += unsigned(next.size());
        }
    };
    auto bestFirst = [&](uint64_t until, int joining) {
        while (!open.empty() && !stopped && physics.calls < until && physics.calls < physics.limit) {
            updateWeight();
            batch.clear();
            size_t count = std::min<size_t>(24, open.size());
            // A fixed batch of 24 can consume several layers' worth of A*
            // credit near a small beam. Keep the final drain full-sized.
            if (joining >= 0) {
                const uint64_t cost = std::max<uint64_t>(1, (openCalls + 12) / (openExpanded + 1));
                count = std::min<uint64_t>(count, std::max<uint64_t>(1, (until - physics.calls) / cost));
            }
            for (size_t i = 0; i < count; i++) batch.push_back(popOpen());
            observe(batch);
            for (auto &e : batch) {
                expand(e, true, joining);
                drop(e);
            }
        }
    };
    course.select(0);
    for (size_t i = 0; i < roots.size(); i++) {
        parent = roots[i];
        wave.push_back(makeEntry(parent, uint32_t(i), 0, false));
    }
    double work = 12.;
    while (!wave.empty() && !stopped && physics.calls < physics.limit) {
        peakWave = std::max(peakWave, wave.size());
        int level = wave.front().depth + 1;
        uint64_t calls = beamCalls, expanded = beamExpanded;
        for (auto &e : wave) {
            expand(e, false, level);
            drop(e);
        }
        wave.clear();
        if (beamExpanded > expanded) {
            double cost = double(beamCalls - calls) / (beamExpanded - expanded);
            work = .62 * work + .38 * std::clamp(cost, 1., 90.);
        }
        if (level < c.T) {
            uint64_t cap = std::min<double>(physics.limit, beamCalls / (1. - share));
            bestFirst(cap, level);
        }
        double remain = std::max(0., physics.limit * (1. - share) - beamCalls);
        size_t width = size_t(remain / (std::max(1, c.T - level) * work));
        width = std::min(maxWidth, std::max<size_t>(8, width));
        select(width);
        if (level < c.T && next.empty()) revive(width);
        for (auto &e : next)
            if (e.fromOpen) {
                ++recovered;
                lineage.flags[e.rec] |= Lineage::backToBeam;
            }
        observe(next);
        wave.swap(next);
    }
    for (auto &e : wave)
        drop(e);
    bestFirst(physics.limit, -1);
    // A cap can land on the final edge of an otherwise successful rejoin.
    // Observe the best unexpanded candidates without simulating new edges.
    if (!stopped && !open.empty()) {
        batch.clear();
        while (!open.empty() && batch.size() < 256) batch.push_back(popOpen());
        observe(batch);
        for (auto &e : batch)
            drop(e);
    }
    for (auto &e : open)
        drop(e);
    course.select(last);
    assert(beamCalls + openCalls == physics.calls);
    fprintf(stderr,
            "[route] {\"window\":%d,\"planner\":%d,\"steps\":%llu,\"limit\":%llu,"
            "\"beam_steps\":%llu,\"open_steps\":%llu,\"tail_steps\":%llu,\"actions\":%llu,"
            "\"beam_expanded\":%llu,\"open_expanded\":%llu,\"duplicates\":%llu,"
            "\"beam_to_open\":%llu,\"open_to_beam\":%llu,\"reweights\":%llu,\"evicted\":%llu,"
            "\"peak_wave\":%zu,\"peak_open\":%zu,\"peak_slots\":%zu,\"slot_bytes\":%zu,"
            "\"rescues\":%u,\"rescue_seeds\":%u,\"hot_bytes\":%zu,\"tail_reuses\":%llu,\"pool_bytes\":%zu,"
            "\"tree_hops\":%d,\"tree_reached\":%d,\"tree_crossings\":%llu,"
            "\"depth\":%d,\"goals\":%zu,\"first_exit\":%llu,\"timeout\":%s}\n",
            window, mode, (unsigned long long)physics.calls, (unsigned long long)physics.limit,
            (unsigned long long)beamCalls, (unsigned long long)openCalls, (unsigned long long)continuationSteps,
            (unsigned long long)actions, (unsigned long long)beamExpanded, (unsigned long long)openExpanded,
            (unsigned long long)duplicates, (unsigned long long)handoff, (unsigned long long)recovered,
            (unsigned long long)reweighted, (unsigned long long)evicted, peakWave, peakOpen, b.nx, b.st,
            lineage.rescues, lineage.rescueSeeds, b.stride(), (unsigned long long)b.tails.hits,
            b.nx * b.stride() + b.tails.bytes(), last, reached, (unsigned long long)crossings, depth,
            R.goals.size(), (unsigned long long)first, stopped ? "true" : "false");
}
}  // namespace route
