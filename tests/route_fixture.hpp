#pragma once
#include "route_search.hpp"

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
