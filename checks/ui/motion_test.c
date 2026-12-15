// SPDX-License-Identifier: Apache-2.0

#include "pet_motion.h"

#include <assert.h>
#include <limits.h>
#include <stdio.h>

/* Independent cumulative end times in the original Jesnieco sheet. */
static const uint16_t ends[9][8] = {
    {280, 390, 500, 640, 780, 1100},
    {120, 240, 360, 480, 600, 720, 840, 1060},
    {120, 240, 360, 480, 600, 720, 840, 1060},
    {140, 280, 420, 700},
    {140, 280, 420, 560, 840},
    {140, 280, 420, 560, 700, 840, 980, 1220},
    {150, 300, 450, 600, 750, 1010},
    {120, 240, 360, 480, 600, 820},
    {150, 300, 450, 600, 750, 1030},
};

static void expect(pet_motion_t *p, uint32_t now, int row, int frame, int dx)
{
    pet_pose_t a = pet_pose(p, now);
    assert(a.row == row && a.frame == frame && a.dx == dx);
}

static void timings(uint32_t start)
{
    pet_motion_t p = {0};
    for (int row = 0; row < 9; ++row) {
        pet_mode(&p, row, start);
        uint32_t now = start;
        for (int i = 0; i < 3; i++) {
            uint32_t cycle = now;
            for (int f = 0; f < 8 && ends[row][f]; f++) {
                expect(&p, now, row, f, 0);
                now = cycle + ends[row][f];
                pet_mode(&p, row, now - 1);
                expect(&p, now - 1, row, f, 0);
            }
            expect(&p, now, row, 0, 0);
        }
        start = now;
    }
}

static void idle(uint32_t t)
{
    pet_motion_t p = {0};
    pet_mode(&p, 0, t);
    for (int i = 0; i < 2; ++i) {
        assert(pet_pose(&p, t + 9199).row == 0);
        expect(&p, t + 9200, 3, 0, 0);
        expect(&p, t + 9899, 3, 3, 0);
        expect(&p, t + 9900, 0, 0, 0);
        expect(&p, t + 21400, 1, 0, 0);
        expect(&p, t + 21930, 1, 4, 23);
        expect(&p, t + 22460, 2, 0, 46);
        expect(&p, t + 22990, 2, 4, 23);
        expect(&p, t + 23520, 0, 0, 0);
        expect(&p, t + 33420, 4, 0, 0);
        expect(&p, t + 34260, 0, 0, 0);
        expect(&p, t + 46460, 2, 0, 0);
        expect(&p, t + 46990, 2, 4, -23);
        expect(&p, t + 47520, 1, 0, -46);
        t += 48580;
        expect(&p, t, 0, 0, 0);
    }
    t += 50000u * 48580u + 22460;
    expect(&p, t, 2, 0, 46);
    expect(&p, t, 2, 0, 46);
    pet_touch(&p, 240, 170, true, t);
    expect(&p, t, 2, 0, 46);
    pet_touch(&p, 240, 170, false, t + 50);
    expect(&p, t + 50, 3, 0, 43);
    expect(&p, t + 750, 0, 0, 0);
}

static void taps(uint32_t t)
{
    pet_motion_t p = {0};
    pet_mode(&p, 0, t);
    pet_touch(&p, 200, 120, true, t);
    expect(&p, t, 0, 0, 0);
    pet_touch(&p, 201, 120, true, t + 40);
    pet_touch(&p, 0, 0, false, t + 60);
    expect(&p, t + 140, 3, 0, 0);
    pet_touch(&p, 204, 117, true, t + 190);
    expect(&p, t + 190, 3, 0, 0);
    pet_touch(&p, 204, 117, false, t + 240);
    expect(&p, t + 240, 4, 0, 0);
    expect(&p, t + 1079, 4, 4, 0);
    expect(&p, t + 1080, 0, 0, 0);

    t += 2000;
    pet_touch(&p, 200, 120, true, t);
    pet_touch(&p, 200, 120, false, t + 50);
    pet_touch(&p, 320, 170, true, t + 90); /* Too far for a double tap. */
    expect(&p, t + 90, 3, 0, 0);
    pet_touch(&p, 320, 170, false, t + 140);
    expect(&p, t + 140, 3, 0, 0);
    pet_touch(&p, 320, 170, true, t + 500); /* Too late. */
    expect(&p, t + 500, 3, 2, 0);
    expect(&p, t + 1199, 0, 1, 0);
    expect(&p, t + 1200, 4, 0, 0);         /* Hold without extra input. */
    pet_touch(&p, 320, 170, false, t + 1550);
    expect(&p, t + 2040, 0, 0, 0);
}

static void strokes(uint32_t t)
{
    pet_motion_t p = {0};
    pet_mode(&p, 0, t);
    pet_touch(&p, 200, 200, true, t);
    pet_cancel_touch(&p);
    pet_touch(&p, INT_MIN, INT_MAX, false, t + 360);
    expect(&p, t + 360, 0, 1, 0);
    expect(&p, t + 740, 0, 4, 0);

    t += 2000;
    pet_touch(&p, 240, 200, true, t);
    pet_touch(&p, 240, 65, true, t + 100);
    expect(&p, t + 100, 4, 0, 0);
    pet_touch(&p, 241, 380, true, t + 280);
    expect(&p, t + 280, 4, 1, 0);
    pet_touch(&p, 230, 380, false, t + 310);
    expect(&p, t + 940, 0, 0, 0);
    t += 1000;
    pet_touch(&p, 120, 150, true, t);
    for (int i = 1; i <= 20; ++i) {
        uint32_t now = t + (uint32_t)i * 100;
        pet_touch(&p, 120, 160 + i * 10, true, now);
        assert(pet_pose(&p, now).row == 4);
    }
    /* No release event. Recover to idle, then accept a fresh tap. */
    assert(pet_pose(&p, t + 3000).dx == 0);
    assert(pet_pose(&p, t + 5100).row == 0);
    pet_touch(&p, 240, 200, true, t + 5200);
    pet_touch(&p, 240, 200, false, t + 5220);
    expect(&p, t + 5220, 3, 0, 0);
}

static void boundaries(void)
{
    pet_motion_t p = {0};
    pet_touch(&p, 240, 150, true, 0);
    expect(&p, 20, 0, 0, 0);
    pet_mode(&p, 0, 30);
    pet_touch(&p, 370, 28, true, 40);  /* Lock button into pet. */
    pet_touch(&p, 240, 120, true, 60);
    pet_touch(&p, 240, 120, false, 80);
    pet_touch(&p, 180, 415, true, 90); /* Footer. */
    pet_touch(&p, 180, 415, false, 120);
    expect(&p, 130, 0, 0, 0);
    pet_touch(&p, 110, 120, true, 140);
    pet_cancel_touch(&p);
    expect(&p, 200, 0, 0, 0);
    for (int row = 1; row <= 8; ++row) {
        uint32_t t = (uint32_t)row * 1000;
        pet_mode(&p, row, t);
        pet_touch(&p, 140, 160, true, t + 10);
        pet_touch(&p, 340, 160, true, t + 20);
        pet_touch(&p, 340, 160, false, t + 25);
        pet_mode(&p, row, t + 130);
        expect(&p, t + 160, row, 1, 0);
    }
    pet_mode(&p, 0, 9000);
    pet_touch(&p, 190, 110, true, 9000);
    pet_touch(&p, 190, 110, false, 9040);
    pet_mode(&p, -1, 9050);
    pet_touch(&p, 190, 110, true, 9060);
    expect(&p, 9070, 0, 0, 0);
    pet_mode(&p, 0, 9080);
    pet_touch(&p, 190, 110, true, 9090);
    expect(&p, 9090, 0, 0, 0);
    pet_touch(&p, 190, 110, false, 9110);
    expect(&p, 9110, 3, 0, 0);
}

/* Irregular redraws, clipped strokes and status changes on a wrapping clock. */
static void mixed_input(void)
{
    pet_motion_t p = {0};
    uint32_t now = UINT32_MAX - 5000;
    uint32_t bits = 42;
    int mode = 0;
    pet_mode(&p, mode, now);
    for (int i = 0; i < 100000; ++i) {
        bits = bits * 1664525u + 1013904223u;
        now += (bits >> 24) + ((i % 73 == 0) ? 40000u : 0u);
        if (i % 51 == 0) {
            mode = bits & 2u ? (int)(bits % 10) - 1 : 0;
            pet_mode(&p, mode, now);
        }
        int x = (int)(bits & 511u);
        int y = (int)((bits >> 9) & 511u);
        pet_touch(&p, x, y, (bits & (3u << 20)) != 0, now);
        pet_pose_t a = pet_pose(&p, now);
        assert(a.row >= 0 && a.row < 9 && a.frame >= 0 && a.frame < 8);
        assert(ends[a.row][a.frame] && a.dx >= -46 && a.dx <= 46);
        if (mode > 0) {
            assert(a.row == mode && a.dx == 0);
        } else if (mode == -1) {
            assert(a.row == 0 && a.frame == 0 && a.dx == 0);
        }
        expect(&p, now, a.row, a.frame, a.dx);
    }
}

int main(void)
{
    timings(0);
    timings(UINT32_MAX - 300);
    idle(UINT32_MAX - 22000);
    taps(UINT32_MAX - 80);
    strokes(UINT32_MAX - 355);
    boundaries();
    mixed_input();
    puts("Jesnieco motion OK");
    return 0;
}
