// Original Win32 fixture for NekoOS #33. All three APIs receive the same triangles.
#pragma once
#include <array>
#include <cmath>
#include <cstdint>
#include <vector>

namespace wind {
using Color = std::uint32_t;
struct Vertex {
    float x, y, z, rhw;
    Color argb;
    float u, v;
};
static_assert(sizeof(Vertex) == 28);

constexpr Color white = 0xffffffffu;
constexpr std::array<Color, 16> atlas{
    0xffef6055, 0xffffc65e, white, white,
    0xff65d8ca, 0xff9174d7, white, white,
    white, white, white, white, white, white, white, white
};

struct Canvas {
    std::vector<Vertex> vertices;
    float w, h, fit, left, top;
    bool screen;

    Canvas(unsigned width, unsigned height, bool d3d9)
        : w(static_cast<float>(width)), h(static_cast<float>(height)),
          fit(std::fmin(w / 320, h / 180)), left((w - 320 * fit) / 2),
          top((h - 180 * fit) / 2), screen(d3d9) {
        vertices.reserve(6000);
    }

    Vertex point(float x, float y, float z, Color c, float u = .875f, float v = .875f) const {
        x = x * fit + left;
        y = y * fit + top;
        // Pretransformed D3D9 coordinates have pixel centers at integer positions.
        if (screen) return {x - .5f, y - .5f, z, 1, c, u, v};
        return {2 * x / w - 1, 1 - 2 * y / h, z, 1, c, u, v};
    }

    void quad(Vertex a, Vertex b, Vertex c, Vertex d) {
        vertices.insert(vertices.end(), {a, b, c, c, d, a});
    }

    void rect(float a, float b, float c, float d, float z, Color color, Color bottom = 0) {
        if (!bottom) bottom = color;
        quad(point(a, b, z, color), point(c, b, z, color),
             point(c, d, z, bottom), point(a, d, z, bottom));
    }

    void line(float x, float y, float u, float v, float r, float z, Color c) {
        const float k = r * .5f / std::hypot(u - x, v - y);
        const float a = (v - y) * k, b = (x - u) * k;
        quad(point(x + a, y + b, z, c), point(u + a, v + b, z, c),
             point(u - a, v - b, z, c), point(x - a, y - b, z, c));
    }

    void circle(float x, float y, float r, float z, Color c) {
        Vertex a = point(x + r, y, z, c);
        for (int i = 1; i <= 40; ++i) {
            const float theta = .15707963268f * static_cast<float>(i);
            const auto b = point(x + r * std::cos(theta), y + r * std::sin(theta), z, c);
            vertices.insert(vertices.end(), {point(x, y, z, c), a, b});
            a = b;
        }
    }

    void triangle(float ax, float ay, float bx, float by, float cx, float cy, float z, Color c) {
        vertices.insert(vertices.end(), {point(ax, ay, z, c), point(bx, by, z, c), point(cx, cy, z, c)});
    }

    void skyline(float t) {
        rect(0, 0, 320, 180, .99f, 0xff101c42);
        rect(0, 35, 320, 139, .98f, 0xff101c42, 0xffc46481);
        for (int i = 0; i < 76; ++i) {
            const float x = 4.f + ((i * 197 + 51) % 310);
            const float y = 5.f + ((i * i * 101 + i * 9) % 73);
            if (std::abs(x - 160) < 7 && std::abs(y - 24) < 7) continue;
            const float r = .45f + .2f * std::sin(i + t * 3);
            rect(x - r, y - r, x + r, y + r, .96f, 0xffffeabe);
            if (i % 9 == 0) {
                rect(x - .2f, y - 2, x + .2f, y + 2, .95f, 0xffffeabe);
                rect(x - 2, y - .2f, x + 2, y + .2f, .95f, 0xffffeabe);
            }
        }
        circle(52, 41, 22, .94f, 0x20ffcc8a);
        circle(52, 41, 17, .93f, 0x28ffcc8a);
        circle(52, 41, 13, .92f, 0xffffe6ae);
        circle(60, 36, 3, .91f, 0xffffd990);
        circle(48, 48, 2, .91f, 0xffffd990);
        for (int i = 0; i < 5; ++i) {
            const float x = 81 + i * 11.f + 4 * std::sin(t);
            const float y = 52 + i * 3.f;
            const float wing = std::cos(t * 3 + i) * 2 - 1;
            line(x, y, x + 3, y + wing, .8f, .9f, 0xff241e48);
            line(x, y, x - 3, y + wing, .8f, .9f, 0xff241e48);
        }
        rect(0, 127, 320, 180, .88f, 0xff613f74, 0xff1a315a);
        for (int i = 0; i < 32; ++i) {
            const float x = i * 10.f, y = 78.f + (i * 71 + 6) % 39;
            rect(x, y, x + 10, 128, .82f, 0xff474875, 0xff342f5e);
            rect(x + 2, y - 2, x + 7, y, .82f, 0xff474875);
            if (i % 3 == 0) rect(x + 4, y - 6, x + 5, y, .82f, 0xff474875);
            for (float row = y + 4; row < 123; row += 6)
                rect(x + 3, row, x + 5, row + 2, .81f, (i % 3) ? 0xff81638b : 0xffffbc72);
            const float a = 129.f + (i * 17) % 19;
            rect(x + 1, a, x + 8, a + .8f, .8f, 0xffbb8298);
        }
        // The second facade is submitted last but must be occluded at (123,115).
        rect(118, 108, 146, 144, .45f, 0xff36768c);
        rect(96, 98, 151, 134, .6f, 0xff955071);
        rect(98, 95, 148, 99, .56f, 0xffdf8a7a);
        rect(116, 105, 148, 109, .44f, 0xff65d8ca);
        for (float x = 100; x < 145; x += 6) {
            rect(x, 101, x + 3, 104, .55f, 0xffffc65e);
            if (x > 118) rect(x, 120, x + 3, 134, .43f, 0xff264761);
        }
        rect(50, 100, 91, 137, .65f, 0xff244668);
        rect(53, 96, 78, 100, .64f, 0xff244668);
        rect(55, 107, 87, 121, .5f, 0x80b4e6f4);
        rect(35, 122, 82, 127, .49f, 0x56b4e6f4);
        rect(0, 152, 320, 165, .16f, 0xff181b36);
        rect(0, 152, 320, 153, .15f, 0xffffad6a);
        for (float x = 4; x < 320; x += 34) {
            rect(x, 165, x + 6, 180, .16f, 0xff181b36);
            rect(x, 141, x + 1, 152, .14f, 0xff181b36);
            circle(x + .5f, 141, 2.8f, .13f, 0x4affc65e);
            circle(x + .5f, 141, 1.4f, .12f, 0xffffdc96);
        }
    }

    void balloon(float t, int steer) {
        const float y = std::sin(t) * 2.f;
        circle(201, 57 + y, 31, .4f, 0xffef6055);
        triangle(172, 68 + y, 230, 68 + y, 201, 101 + y, .38f, 0xffc63d5c);
        rect(193, 91 + y, 209, 94 + y, .37f, 0xffffc65e);
        quad(point(180, 39 + y, .35f, white, 0, 0), point(222, 39 + y, .35f, white, .5f, 0),
             point(222, 79 + y, .35f, white, .5f, .5f), point(180, 79 + y, .35f, white, 0, .5f));
        circle(201, 59 + y, 7, .33f, 0xffffedc5);
        circle(201, 59 + y, 5, .32f, 0xff582f6a);
        triangle(201, 55 + y, 204, 61 + y, 198, 61 + y, .31f, 0xffffedc5);
        const float x = 201.f + steer * 4.f + 2 * std::sin(t * 1.5f);
        line(192, 93 + y, x - 7, 114 + y, 1, .34f, 0xffffda96);
        line(210, 93 + y, x + 7, 114 + y, 1, .34f, 0xffffda96);
        circle(x, 111 + y, 5, .3f, 0xff1e1a3b);
        for (int i : {-1, 1}) {
            triangle(x + i * 4.f, 104 + y, x + i * 4.f, 110 + y, x, 109 + y, .29f, 0xff1e1a3b);
            circle(x + i * 2.f, 111 + y, .65f, .28f, 0xffffc65e);
        }
        rect(x - 7, 114 + y, x + 7, 122 + y, .27f, 0xffbb5c49);
        rect(x - 8, 114 + y, x + 8, 116 + y, .26f, 0xffffc65e);
        rect(x - 1, 116 + y, x + 1, 122 + y, .25f, 0xffff9162);
    }

    void draw(unsigned frame, bool lamp, int steer) {
        vertices.clear();
        const float t = static_cast<float>(frame % 7200) / 30;
        skyline(t);
        balloon(t, steer);
        circle(21, 21, 8, .08f, 0xff28325a);
        circle(21, 21, 5, .07f, lamp ? 0xff53e3ad : 0xff666b93);
    }
};
} // namespace wind
