/* No X server required. Compile against the same implementation as the
 * packaged viewer. */
#define NEKO_DESKTOP
#include "../compat/windows/runner/frame.c"
#include <assert.h>

int main(void) {
    unsigned long desk[] = {0, 27, 1280, 773};
    unsigned long border[] = {5, 5, 29, 5};
    XSizeHints hints = {0};
    struct bounds box;
#define fit(w, h) fit_geometry(&box, 1280, 800, desk, border, (w), (h), &hints)
    assert(!fit(960, 600));
    assert(!fit(1270, 739));
    assert(fit(1280, 778));
    assert(box.x == 3 && box.y == 27 && box.w == 1264 && box.h == 739);
    assert(fit(960, 778));
    assert(box.x == 155 && box.y == 27 && box.w == 960 && box.h == 739);
    assert(fit(1280, 600));
    assert(box.x == 3 && box.y == 96 && box.w == 1264 && box.h == 600);
    hints.flags = PMinSize;
    hints.min_width = 1268;
    assert(fit(1280, 778) && box.w == 1270);
    hints.min_width = 1280;
    assert(!fit(1280, 778));
    hints.min_width = 0;
    hints.min_height = 740;
    assert(!fit(1280, 778));
    hints.min_height = 739;
    assert(fit(1280, 778));
    hints.flags = PMaxSize;
    hints.max_width = 1000;
    hints.max_height = 800;
    assert(!fit(1280, 778));
    hints.flags = PAspect;
    assert(!fit(1280, 778));
    hints.flags = PResizeInc;
    hints.width_inc = 8;
    assert(!fit(1280, 778));
    hints.flags = 0;
    desk[0] = 50;
    assert(!fit(1280, 778));
    desk[2] = 1230;
    assert(fit(1280, 778));
    assert(box.x == 52 && box.w == 1216);
    desk[3] = 32;
    assert(!fit(1280, 778));
    desk[3] = 773;
    border[1] = 0xffffffffu;
    assert(!fit(1280, 778));
    memset(border, 0, sizeof(border));
    assert(!fit(1280, 778));
    puts("work area ok");
    return 0;
}
