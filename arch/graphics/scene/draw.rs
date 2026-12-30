//! Same pixel-art scene on both APIs, drawn with integer-aligned SDL rectangles.
use super::{
    sdl::{Rect, Window},
    Api, Checked,
};
use std::ptr;

type Rgb = [u8; 3];
const INK: Rgb = [16, 22, 47];
const MILK: Rgb = [250, 245, 217];
const PEACH: Rgb = [255, 150, 106];
const MINT: Rgb = [100, 233, 200];
const LILAC: Rgb = [184, 165, 255];
const SKY: [[Rgb; 5]; 2] = [
    [
        [26, 29, 71],
        [44, 56, 112],
        [70, 92, 155],
        [133, 132, 188],
        [246, 172, 156],
    ],
    [
        [25, 68, 95],
        [42, 110, 147],
        [76, 162, 183],
        [148, 216, 198],
        [246, 227, 169],
    ],
];
// Neko, looking at the sky.
const CAT: [&[u8]; 18] = [
    b"  ##        ##  ",
    b"  #w#      #w#  ",
    b"  #wp######pw#  ",
    b"  #wwwwwwwwww#  ",
    b" #wwwwwwwwwwww# ",
    b" #www#wwww#www# ",
    b" #www#wwww#www# ",
    b" #wppww##wwppw# ",
    b"  #wwwwwwwwww#  ",
    b"   ##########   ",
    b"   #ssssssss#   ",
    b"  #w#ss##ss#w#  ",
    b"  #ww#s#ww#ww#  ",
    b"  #www#wwwwww#  ",
    b"  #wwwwwwwwww#  ",
    b"   #www##www#   ",
    b"   #www##www#   ",
    b"   ##########   ",
];

struct Painter<'a> {
    window: &'a Window,
    color: Rgb,
    ok: bool,
    points: Vec<(i32, i32, Rgb)>,
    check: bool,
}

impl Painter<'_> {
    fn ink(&mut self, c: Rgb) {
        if c != self.color {
            self.ok &= unsafe {
                (self.window.s.SetRenderDrawColor)(self.window.renderer, c[0], c[1], c[2], 255)
            };
            self.color = c;
        }
    }
    fn rect(&mut self, x: i32, y: i32, w: i32, h: i32, c: Rgb) {
        self.ink(c);
        let rect = Rect(
            (x * 4) as f32,
            (y * 4) as f32,
            (w * 4) as f32,
            (h * 4) as f32,
        );
        self.ok &= unsafe { (self.window.s.RenderFillRect)(self.window.renderer, &rect) };
    }
    fn point(&mut self, x: i32, y: i32, c: Rgb) {
        if self.check {
            self.points.push((x * 4 + 2, y * 4 + 2, c))
        }
    }
    fn text(&mut self, x: i32, y: i32, text: &'static [u8], c: Rgb) {
        self.ink(c);
        self.ok &= unsafe {
            (self.window.s.RenderDebugText)(
                self.window.renderer,
                (x * 4) as f32,
                (y * 4) as f32,
                text.as_ptr().cast(),
            )
        }
    }
    fn verify(&self) -> Checked<()> {
        if !self.ok {
            return Err("draw");
        }
        if !self.check {
            return Ok(());
        }
        let s = &self.window.s;
        let pixels = unsafe { (s.RenderReadPixels)(self.window.renderer, ptr::null_mut()) };
        if pixels.is_null() {
            return Err("readback");
        }
        let ok = self.points.len() == 9
            && self.points.iter().all(|(x, y, color)| {
                let (mut r, mut g, mut b, mut a) = (0, 0, 0, 0);
                let got =
                    unsafe { (s.ReadSurfacePixel)(pixels, *x, *y, &mut r, &mut g, &mut b, &mut a) };
                got && matches_color(*color, [r, g, b])
            });
        unsafe { (s.DestroySurface)(pixels) }
        if !ok {
            return Err("pixels");
        }
        Ok(())
    }
}

fn matches_color(expected: Rgb, actual: Rgb) -> bool {
    expected
        .into_iter()
        .zip(actual)
        .all(|(a, b)| a.abs_diff(b) <= 2)
}

fn triangle(x: i32, period: i32) -> i32 {
    (x.rem_euclid(2 * period) - period).abs()
}

pub fn paint(
    window: &Window,
    api: Api,
    size: (i32, i32),
    tick: i32,
    day: bool,
    check: bool,
) -> Checked<()> {
    let (w, h) = (size.0 / 4, size.1 / 4);
    let mut p = Painter {
        window,
        color: [0, 0, 0],
        ok: true,
        check,
        points: Vec::new(),
    };
    let sky = SKY[day as usize];
    let accent = if day { MINT } else { PEACH };
    p.ink(sky[0]);
    p.ok &= unsafe { (window.s.RenderClear)(window.renderer) };
    let skyline = h - 20;
    for y in 0..skyline {
        let q = y * 100 / skyline;
        let band = (q / 25) as usize;
        let mut color = [0; 3];
        for (i, c) in color.iter_mut().enumerate() {
            *c = ((sky[band][i] as i32 * (25 - q % 25) + sky[band + 1][i] as i32 * (q % 25)) / 25)
                as u8;
        }
        p.rect(0, y, w, 1, color);
    }
    for i in 0..22 {
        let x = 4 + (i * 53 + 23) % (w - 8);
        let y = 4 + (i * 19 + 5) % (skyline - 16);
        let c = if triangle(tick + i * 8, 31) > 20 {
            MILK
        } else {
            sky[3]
        };
        p.rect(x, y, 1, 1, c);
        if i % 7 == 0 {
            p.rect(x - 1, y, 3, 1, c);
            p.rect(x, y - 1, 1, 3, c);
        }
    }
    let moon = (w - 25, skyline / 2 - 2);
    for dy in -10i32..=10 {
        let radius = ((110 - dy * dy) as f32).sqrt() as i32;
        p.rect(
            moon.0 - radius,
            moon.1 + dy,
            radius * 2 + 1,
            1,
            if dy > 5 { accent } else { MILK },
        )
    }
    // A slowly drifting light and its trail.
    let comet = 12 + (tick / 2) % (w - 55);
    p.rect(comet - 6, 13, 6, 1, sky[3]);
    p.rect(comet, 13, 2, 1, MILK);
    for x in 0..w {
        let peak = triangle(x + 7, 22) / 2 + triangle(x + 11, 16) / 2;
        let ridge = triangle(x + 16, 31) / 4 + triangle(x + 6, 21) / 4;
        p.rect(
            x,
            skyline - peak,
            1,
            peak + 1,
            if day { [44, 112, 130] } else { [69, 65, 123] },
        );
        p.rect(
            x,
            skyline - ridge + 1,
            1,
            ridge + 2,
            if day { [28, 82, 102] } else { [44, 48, 94] },
        );
    }
    p.rect(0, skyline + 1, w, h - skyline, sky[1]);
    for i in 0..15 {
        let x = moon.0 + triangle(tick / 4 + i * 8, 15) - 10;
        p.rect(
            x,
            skyline + 1 + i,
            4 + triangle(2 + i, 6),
            1,
            if i % 3 == 1 { accent } else { sky[3] },
        );
    }
    // The ledge and foreground stay locked to the bottom at either resolution.
    let (cx, cy) = (w / 3 - 9, h - 29);
    for x in 0..w {
        let y = h - 10 + (triangle(x + 8, 15) / 7);
        p.rect(x, y, 1, h - y, INK);
        p.rect(x, y, 1, 1, if day { [39, 148, 126] } else { [94, 85, 154] });
    }
    for x in [6, 12, w - 8, w - 3] {
        let y = h - 14 - (x % 4);
        p.rect(x - 1, y, 2, 9, INK);
        for j in 0..5 {
            p.rect(x - j, y - 10 + j * 3, 1 + j * 2, 4, INK)
        }
    }
    let tail = triangle(tick, 20) / 8;
    p.rect(cx - 6, cy + 14, 10, 3, INK);
    p.rect(cx - 7, cy + 11 - tail, 3, 5 + tail, INK);
    p.rect(cx - 6, cy + 12 - tail, 1, 4 + tail, MILK);
    p.rect(cx - 5, cy + 15, 7, 1, MILK);
    p.rect(cx - 3, cy + 10 + tail / 2, 8, 2, accent);
    for (dy, line) in CAT.iter().enumerate() {
        let mut x = 0;
        while x < line.len() {
            let value = line[x];
            let width = line[x..].iter().take_while(|c| **c == value).count();
            let color = match value {
                b'w' => MILK,
                b'p' => PEACH,
                b's' => accent,
                _ => INK,
            };
            if value != b' ' {
                p.rect(cx + x as i32, cy + dy as i32, width as i32, 1, color)
            }
            x += width;
        }
    }
    p.text(
        4,
        4,
        match api {
            Api::Gl => b"OPENGL\0",
            Api::Vk => b"VULKAN\0",
        },
        MILK,
    );
    p.text(
        19,
        4,
        if usize::BITS == 32 {
            b"/ 32 BIT\0"
        } else {
            b"/ 64 BIT\0"
        },
        MINT,
    );
    for (i, c) in [PEACH, LILAC, MINT].into_iter().enumerate() {
        p.rect(5 + 4 * i as i32, h - 5, 3, 2, c);
        p.point(6 + 4 * i as i32, h - 5, c);
    }
    if day {
        p.rect(22, h - 5, w - 28, 2, sky[0]);
        p.rect(22, h - 5, 1 + (tick % 120) * (w - 29) / 119, 2, MINT);
    } else {
        p.rect(w - 23, h - 7, 18, 6, MILK);
        p.text(w - 19, h - 5, b"SPACE\0", INK);
    }
    p.point(0, 0, sky[0]);
    p.point(moon.0, moon.1, MILK);
    p.point(cx + 5, cy + 5, INK);
    p.point(cx + 6, cy + 5, MILK);
    p.point(cx + 8, cy + 10, accent);
    p.point(0, h - 2, INK);
    p.verify()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn readback_requires_each_channel_and_correct_palette() {
        assert!(matches_color([0, 47, 255], [2, 45, 254]));
        assert!(!matches_color(PEACH, MINT));
        assert!(!matches_color([0, 47, 255], [3, 47, 255]));
        assert!(CAT.iter().all(|line| line.len() == 16));
    }
}
