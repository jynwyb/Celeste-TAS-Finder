// Self-contained planner checks. No game, map file, TAS or simulator process required.
#include "route_search.hpp"
#include <iostream>
#include <map>
#include <stdexcept>
using beam2::Node;
using lite::World;

static World room(int height = 184) {
    World w{};
    w.bl = w.bt = w.gx0 = w.gy0 = 0;
    w.br = 160;
    w.bb = height;
    w.gh = 36;
    w.gw = 24;
    w.g.assign(w.gw * w.gh, 0);
    return w;
}

static Node spawn(const World &w, int x, int y) {
    Node n{};
    initWorld(n.s, w);
    n.s.x = x;
    n.s.y = y;
    n.s.dashes = 1;
    n.s.face = 1;
    n.s.vx = 130;
    return n;
}

static void exits() {
    for (int height : {180, 184, 192, 240}) {
        auto w = room(height);
        w.rms.push_back({0, float(height), 160, 184});
        w.rms.push_back({160, 0, 160, float(height)});
        const int bottom = height == 184 ? 180 : height;
        auto at = [&](int x, int y) {
            auto s = spawn(w, x, y).s;
            lite::LSim(w).bounds(s);
            return s;
        };
        assert(w.playBottom() == bottom && w.bb == height);
        assert(at(80, bottom).exit == 0);
        assert(at(80, bottom + 1).exit == 4);
        assert(at(159, bottom - 1).exit == 1);
        assert(at(159, bottom).exit == 0);
        w.exitD = false;
        assert(at(80, bottom + 1).exit == 0);
        assert(at(80, bottom + 16).dead);
        w.exitD = true;
        w.rms.clear();
        assert(at(80, bottom + 1).exit == 0);
    }
}

static void scoring() {
    auto w = room();
    std::vector<Node> track{spawn(w, 32, 120), spawn(w, 128, 120)};
    route::Travel map(w, track, true);
    assert(map.bytes() > 0);
    assert(map(100, 120, 8) < map(32, 120, 8));
    for (float u = 1; u <= 48; u++)
        assert(map(45, 158, u) <= map(45, 158, u - 1) + .001f);
    auto alt = track[0];
    alt.s.rx = .01f;
    route::Guide g(w, track, 0, 0);
    assert(g(alt).align > g(track[0]).align);
    alt.s.igt = -12;
    assert(std::isfinite(g(alt).remaining));
    w.br = 1e6;
    route::Travel fallback(w, track, true);
    assert(fallback.bytes() == 0 && std::isfinite(fallback(123, 120, 0)));
}

static void freeze() {
    auto w = room();
    lite::setCP(w);
    lite::LSim m(w);
    auto a = spawn(w, 40, 100), b = a;
    auto dash = beam2::mk(1, 0, 0, 0, 1);
    route::Counter partial{m, w, 0, 2};
    try {
        beam2::apply(partial, b, dash);
        throw std::runtime_error("budget allowed a partial dash");
    } catch (const route::Exhausted &) {
    }
    assert(partial.calls == 2 && b.s.freeze);
    route::Counter full{m, w, 0, 10};
    beam2::apply(full, a, dash);
    assert(full.calls == 4 && !a.s.freeze && a.s.igt == 1);
}

static uint64_t run(int mode, bool feedback, uint64_t steps, int id) {
    auto w = room();
    w.rms.push_back({160, 0, 160, 184});
    lite::setCP(w);
    std::vector<Node> roots{spawn(w, 128, 112), spawn(w, 123, 112)};
    roots[1].s.igt = -2;
    std::vector<Node> track;
    for (int i = 0; i <= 22; i++) {
        track.push_back(spawn(w, 128 + 2 * i, 112));
        track.back().s.igt = i;
    }
    std::map<std::string, double> options{{"planner", double(mode)},
                                          {"steps", double(steps)},
                                          {"frontierMiB", 8},
                                          {"feedBack", double(feedback)},
                                          {"openShare", .34}};
    auto get = [&](const char *key, double d) {
        auto it = options.find(key);
        return it == options.end() ? d : it->second;
    };
    beam2::Cfg cfg;
    cfg.T = 24;
    cfg.width = 12;
    cfg.maxGoals = 50;
    int observed = 0;
    uint64_t hash = 1;
    cfg.see = [&](uint32_t, const Node &n) {
        assert(!n.s.dead && !n.s.freeze && !n.s.exit);
        hash = beam2::mix(hash, beam2::exact(n));
        ++observed;
    };
    cfg.goal = [](const Node &n) {
        return n.s.exit == 1 ? 1 : -1;
    };
    beam2::Result result;
    route::Lineage lineage;
    uint64_t suffix = 0;
    route::run(result, w, roots, cfg, track, 1, 22, get, id, suffix, lineage);
    assert(suffix == 0);
    if (steps >= 10000)
        assert(observed && !result.goals.empty());
    for (auto &g : result.goals) {
        int root = -1;
        auto seq = beam2::path(result, g.rec, &root);
        assert(root == 0 || root == 1);
        assert(int(seq.size()) == g.t);
        seq.push_back(g.a);
        auto n = roots[root];
        for (auto act : seq)
            beam2::apply(lite::LSim(w), n, act);
        beam2::fixExit(n.s);
        auto &s = result.s(g);
        assert(n.s.exit == 1 && n.s.x == s.x && n.s.igt == s.igt && n.s.vx == s.vx && n.s.y == s.y);
    }
    for (auto r : result.B.fre)
        assert(r < result.B.nx);
    assert(result.B.fre.size() == result.B.nx);
    return hash;
}
int main() {
    exits();
    scoring();
    freeze();
    for (int mode = 1; mode <= 3; mode++) {
        run(mode, true, 2, mode + 10);
        auto hash = run(mode, true, 24000, mode);
        if (mode == 3)
            assert(hash == run(mode, true, 24000, mode + 20));
    }
    run(3, false, 24000, 4);
    std::cout << "route regression checks passed\n";
}
