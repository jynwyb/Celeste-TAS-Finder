// Compile at the repository root with g++ -std=c++17 -Icpp native/tests/test_spikes.cpp -o /tmp/test_spikes
#include "lite2.hpp"
#include <cassert>
#include <iostream>

using namespace lite;

static bool touches(int y, bool duck, float initial_vy = 0) {
    World room{};
    room.gx0 = room.gy0 = 0;
    room.gw = room.gh = 32;
    room.g.assign(room.gw * room.gh, 0);
    room.bl = room.bt = 0;
    room.br = room.bb = 256;
    room.spikes.push_back({{96, 37, 8, 3}, 0});
    S player;
    player.x = 96;
    player.y = y;
    player.duck = duck;
    player.vy = initial_vy;
    // Test the active dash, during which a crouch is retained in midair.
    player.st = DASH;
    player.ddx = 1;
    player.vx = 240;
    player.cow = 0.1f;
    LSim sim(room);
    sim.step(player, {});
    assert(player.y == y && player.duck == duck);
    return player.dead;
}

int main() {
    for (bool duck : {false, true}) {
        // The hurtbox bottom is y-2. Its first and last overlaps from above
        // kill the player, while contact from below or moving up does not.
        assert(!touches(39, duck));
        assert(touches(40, duck));
        assert(touches(41, duck));
        assert(touches(42, duck));
        assert(!touches(43, duck));
        assert(!touches(42, duck, -20));
    }
    std::cout << "spike contacts passed\n";
}
