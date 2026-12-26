// The same queue must reach the last room even after a late first crossing.
#include "route_fixture.hpp"
#include <iostream>

static void transitions() {
    auto w = room();
    w.triggers = {{{160,0,160,184}, "wrong"}, {{160,50,160,100}, "right"}};
    w.expectedRoom = 1;
    assert(w.trigger(162, 40) == 0 && w.trigger(162, 60) == 1 && w.trigger(159, 60) < 0);
    auto dest = room();
    dest.bl = 160;
    dest.br = 320;
    lite::setCP(dest);
    const auto entry = spawn(dest, 164, 64);
    const route::RoomTransition link{1, 1, 40, {"R", "K"}};
    auto exit = spawn(w, 157, 80);
    exit.s.igt = 8;
    exit.s.vx = 170.5f;
    exit.s.vy = -21.5f;
    exit.s.dashes = 0;
    exit.s.rx = .4f;
    exit.s.ry = -.1f;
    exit.s.dcd = .1f;
    lite::LSim(w).bounds(exit.s);
    Node n = exit;
    assert(link.enter(n, dest, entry));
    assert(n.room == 1 && n.elapsed() == 48 && n.s.igt == 0 && !n.s.exit && n.s.exitRoom == -1);
    assert(n.s.x == 164 && n.s.y == 80 && n.s.vx == 170 && n.s.vy == -22);
    assert(!n.s.rx && !n.s.ry && n.s.dcd == .1f && n.pj && n.s.dashes == 1);
    Keys held;
    unsigned prev = kmask(link.inputs.back());
    beam2::emitKey(lite::LSim(dest), n, beam2::mk(1, 0, 1, 0), prev, held);
    assert(held == Keys{"R,K"} && n.s.jb <= 0);
    n = exit;
    n.s.exitRoom = 0;
    assert(!link.enter(n, dest, entry));
    n = exit;
    n.s.exit = 2;
    assert(!link.enter(n, dest, entry));
    n = exit;
    n.s.x = 330;
    assert(!link.enter(n, dest, entry));
    n = exit;
    dest.g[9*dest.gw + 20] = 1;
    assert(!link.enter(n, dest, entry));
    dest.g[9*dest.gw + 20] = 0;
    for (int side : {2,3,4}) {
        auto p = spawn(w, side == 2 ? 162 : 73, side == 3 ? 181 : 1);
        p.s.exitRoom = 0;
        p.s.exit = side;
        p.s.vy = -60;
        beam2::fixExit(p.s);
        auto base = spawn(w, 80, side == 3 ? 170 : 12);
        route::RoomTransition edge{side, 0, 37, {}};
        assert(edge.enter(p, w, base));
        if (side == 2) assert(p.s.x == 155 && p.s.y == 1 && p.s.vx == 130);
        if (side == 3) assert(p.s.x == 73 && p.s.y == 170 && p.s.vx == 0 && p.s.vy == -105);
        if (side == 4) assert(p.s.x == 73 && p.s.y == 12 && p.s.vy == 0);
    }
}

static void threeRooms() {
    // The reference exits A after one tick. No root can match that time.
    // Both subsequent sections must remain reachable with a later A exit.
    auto a = room(), b = room(), c = room();
    b.bl = a.br;
    b.br = c.bl = 176;
    c.br = 192;
    a.triggers.push_back({{160,0,16,184}, "B"});
    b.triggers.push_back({{176,0,16,184}, "C"});
    c.triggers.push_back({{192,0,16,184}, "D"});
    b.clouds.push_back({300, 150, false});
    c.flb.push_back({{320, 130, 16, 16}, false});
    auto reference = [](const World &w, int x, int duration) {
        lite::setCP(w);
        std::vector<Node> track;
        for (int i = 0; i <= duration; ++i) {
            auto n = spawn(w, x + 2 * i, 138);
            n.s.igt = i;
            track.push_back(n);
        }
        return track;
    };
    auto ta = reference(a, 155, 1), tb = reference(b, 164, 8), tc = reference(c, 180, 12);
    tb[0].s.dashes = 2;
    tb[0].s.cl[0].off = true;
    tc[0].s.fl[0].x = 320;
    tc[0].s.fl[0].y = 130;
    const Keys first{"L", "L", "L", "", "", "K"}, second{"G", "G", "G", "G"};
    route::Course course;
    course.add(a, ta);
    course.links.push_back({1, 0, 5, first});
    course.add(b, tb);
    course.links.push_back({1, 0, 3, second});
    course.add(c, tc);
    assert(course.rooms[1].start == 6 && course.rooms[2].start == 17);
    lite::setCP(a);
    std::vector<Node> roots{spawn(a, 150, 80)};
    beam2::Cfg cfg;
    cfg.T = 21;
    cfg.width = 3;
    cfg.maxGoals = 32;
    int middle = 0, observed = 0, calls = 0;
    cfg.filt = [&](const Node &n, beam2::Act act) {
        if (n.room == 1 && n.s.igt == 0) {
            assert(n.entered > 6 && n.s.y < 120 && n.s.dashes == 2 && n.pj && n.s.cl[0].off);
            assert(lite::S::on == (1u << 1));
            ++middle;
        }
        bool walk = act == beam2::mk(1,0,0,0) || act == beam2::mk(0,0,0,0);
        calls += walk;
        return walk;
    };
    cfg.see = [&](uint32_t, const Node &n) {
        assert(n.room == 2 && n.s.y < 138 && n.s.fl[0].x == 320 && (lite::S::on & (1u << 7)));
        ++observed;
    };
    cfg.goal = [&](const Node &n) {
        assert(n.room == 2 && n.s.exit == 1 && n.elapsed() <= 29);
        return 1;
    };
    auto option = [](std::string key, double d) {
        return key == "steps" ? 3200. : key == "frontierMiB" ? 8. : d;
    };
    beam2::Result result;
    route::Lineage lineage;
    route::run_acebeam(result, course, roots, cfg, 1, 29, option, 3, 0, lineage);
    assert(calls == 3200 && middle && observed && !result.goals.empty());
    bool faster = false;
    for (auto &g : result.goals) {
        int root = -1;
        auto path = beam2::path(result, g.rec, &root);
        assert(root == 0 && int(path.size()) == g.t);
        path.push_back(g.a);
        Keys keys;
        Node end;
        assert(course.replay(roots[0], path, {}, keys, end));
        const Node &goal = result.node(g);
        assert(end.room == 2 && end.s.exit == 1 && end.s.igt == goal.s.igt);
        assert(end.s.x == goal.s.x && end.s.y == goal.s.y && end.s.vx == goal.s.vx && end.s.vy == goal.s.vy);
        assert(end.elapsed() == int(path.size()) + 8 && end.entered == goal.entered);
        assert(keys.size() == path.size() + first.size() + second.size());
        auto i = std::search(keys.begin(), keys.end(), first.begin(), first.end());
        assert(i != keys.end() && std::search(i, keys.end(), second.begin(), second.end()) != keys.end());
        faster |= course.relative(end) < 12;
    }
    assert(faster && result.B.fre.size() == result.B.nx);
}

int main() {
    transitions();
    threeRooms();
    std::cout << "Cross-room AB checks passed\n";
}
