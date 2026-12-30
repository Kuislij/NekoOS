//! Eight-second A/V reference for NekoOS. Raw RGB24 on stdout or stereo
//! S16LE with --clip-pcm. No display, wall clock, input assets or random seed.
use std::io::{self, Write};

const W: i32 = 320;
const H: i32 = 180;
const RATE: i32 = 30;
const SECONDS: i32 = 8;
const SAMPLES: i32 = 48_000 / RATE;
type Rgb = [u8; 3];
const DARK: Rgb = [13, 21, 44];
const CREAM: Rgb = [255, 242, 199];
const GOLD: Rgb = [255, 186, 98];
const MINT: Rgb = [91, 233, 201];
const RED: Rgb = [219, 83, 70];

fn mix(a: Rgb, b: Rgb, q: i32, total: i32) -> Rgb {
    let n = q.clamp(0, total);
    std::array::from_fn(|i| ((i32::from(a[i]) * (total - n) + i32::from(b[i]) * n) / total) as u8)
}

fn wave(t: i32, n: i32) -> i32 {
    (t.rem_euclid(2 * n) - n).abs()
}

fn pulse(t: i32) -> bool {
    (15..18).contains(&t.rem_euclid(RATE))
}

struct Frame(Vec<u8>);

impl Frame {
    fn new() -> Self {
        Self(vec![0; (W * H * 3) as usize])
    }

    fn pixel(&mut self, x: i32, y: i32, c: Rgb) {
        if (0..W).contains(&x) && (0..H).contains(&y) {
            let at = ((y * W + x) * 3) as usize;
            self.0[at..at + 3].copy_from_slice(&c);
        }
    }

    fn read(&self, x: i32, y: i32) -> Rgb {
        let at = ((y * W + x) * 3) as usize;
        self.0[at..at + 3].try_into().unwrap()
    }

    fn block(&mut self, x: i32, y: i32, w: i32, h: i32, c: Rgb) {
        for j in y.max(0)..(y + h).min(H) {
            for i in x.max(0)..(x + w).min(W) {
                self.pixel(i, j, c);
            }
        }
    }

    fn circle(&mut self, x: i32, y: i32, r: i32, c: Rgb) {
        for j in -r..=r {
            let dx = ((r * r - j * j) as f32).sqrt() as i32;
            self.block(x - dx, y + j, 2 * dx + 1, 1, c);
        }
    }

    fn glow(&mut self, x: i32, y: i32, r: i32, c: Rgb, power: i32) {
        for j in (y - r).max(0)..=(y + r).min(H - 1) {
            for i in (x - r).max(0)..=(x + r).min(W - 1) {
                let d = (r * r - (j - y).pow(2) - (i - x).pow(2)).max(0);
                let a = d * power / (r * r);
                self.pixel(i, j, mix(self.read(i, j), c, a * a, 10000));
            }
        }
    }

    fn sky(&mut self, t: i32) {
        let colors = [
            [17, 26, 65],
            [46, 60, 127],
            [114, 102, 166],
            [223, 132, 155],
            [255, 194, 123],
        ];
        for y in 0..100 {
            let i = (y / 25) as usize;
            self.block(0, y, W, 1, mix(colors[i], colors[i + 1], y % 25, 25));
        }
        for i in 0..76 {
            let x = (7 + i * 117) % W;
            let y = (3 + i * i * 5 + i * 11) % 70;
            let c = mix(self.read(x, y), CREAM, wave(t + i * 13, 30) + 10, 40);
            self.pixel(x, y, c);
            if i % 12 == 0 {
                self.block(x, y - 2, 1, 5, c);
                self.block(x - 1, y, 3, 1, c);
            }
        }
        self.glow(88, 52, 48, GOLD, 51);
        self.circle(88, 52, 18, CREAM);
        self.circle(81, 47, 3, [249, 218, 176]);
        self.circle(89, 42, 2, [249, 218, 176]);
        self.circle(96, 59, 4, [249, 218, 176]);
        for i in 0..18 {
            let y = 52 + i * 71 % 42;
            let x = ((i * 73 + t / (3 + i % 4)) % (W + 60)) - 40;
            let c = mix(self.read(12, y), [229, 164, 185], 3, 4);
            self.block(x, y, 7 + i * 7 % 33, 2, c);
            self.block(x + 6, y - 2, 7 + i * 7 % 15, 2, c);
        }
        // Three gulls in an eight-second loop.
        for i in 0..3 {
            let x = (t + i * 11) * 3 / 2 % 360 - 20;
            let y = 21 + i * 5 + wave(t + 20 * i, 40) / 4;
            let rise = wave(t + i * 4, 10) / 3 - 1;
            for step in -4i32..=4 {
                self.pixel(x + step, y - (step.abs() * rise / 3), DARK);
            }
        }
        for x in 0..W {
            let ridge = 79 + wave(x + 10, 28) / 3 - wave(x + 4, 64) / 4 + wave(x, 11) / 4;
            self.block(x, ridge, 1, 101 - ridge, [97, 80, 135]);
            let lower = 94 - wave(x + 18, 45) / 3 + wave(x + 8, 21) / 4;
            self.block(x, lower, 1, 102 - lower, [47, 53, 101]);
        }
        for i in 0..30 {
            let x = i * 12 - 2;
            let y = 98 - (i * 13 % 9);
            self.block(x, y, 11, 12, [30, 43, 82]);
            for j in 0..3 {
                if (i * 3 + j) % 7 < 5 {
                    self.block(
                        x + 1 + j * 3,
                        y + 2,
                        2,
                        2,
                        if i % 2 == 0 { GOLD } else { [235, 138, 119] },
                    );
                }
            }
        }
    }

    fn lighthouse(&mut self, t: i32) {
        let (x, y) = (244, 48);
        let direction = wave(t, 60) - 30;
        for i in 0..x {
            let width = (x - i) / 12 + 1;
            let mid = y + direction * (x - i) / 170;
            for py in (mid - width).max(0)..=(mid + width).min(98) {
                let c = self.read(i, py);
                self.pixel(
                    i,
                    py,
                    mix(c, CREAM, i * (2 * width - (py - mid).abs()), 980 * width),
                );
            }
        }
        for dy in 0..46 {
            let half = 6 + dy / 9;
            let paint = if (dy / 10) % 2 == 0 {
                [242, 202, 177]
            } else {
                RED
            };
            self.block(x - half - 1, y + 5 + dy, 2 * half + 2, 1, DARK);
            self.block(x - half, y + 5 + dy, 2 * half, 1, paint);
            self.block(
                x + 2,
                y + 5 + dy,
                half - 2,
                1,
                mix(paint, [44, 44, 87], 4, 9),
            );
        }
        self.block(x - 9, y + 4, 19, 3, DARK);
        self.block(x - 6, y - 6, 13, 11, DARK);
        self.block(x, y - 18, 1, 13, DARK);
        self.pixel(x, y - 18, GOLD);
        for i in 0..6 {
            self.block(x - i - 2, y - 11 + i, 2 * i + 5, 1, [102, 43, 71]);
        }
        for i in 0..2 {
            self.block(x - 3, y + 10 + i * 20, 3, 5, DARK);
            self.block(x - 3, y + 11 + i * 20, 2, 3, GOLD);
        }
        for i in 0..65 {
            let height = (64 - i) / 4 + wave(i, 8) / 2;
            self.block(x - i, 103 - height, 1, height + 1, [25, 30, 65]);
            self.block(x + i, 103 - height, 2, height + 1, [25, 30, 65]);
        }
        self.block(x + 8, 80, 29, 11, DARK);
        self.block(x + 6, 77, 33, 4, RED);
        for i in 0..4 {
            self.block(x + 11 + i * 6, 83, 3, 4, GOLD);
        }
        // The middle of this lamp is an independent audio sync target.
        self.glow(
            x,
            y,
            if pulse(t) { 30 } else { 14 },
            GOLD,
            if pulse(t) { 97 } else { 58 },
        );
        self.block(
            x - 5,
            y - 4,
            11,
            8,
            if pulse(t) { [255; 3] } else { [161, 91, 62] },
        );
    }

    fn sea(&mut self, t: i32) {
        for y in 103..H {
            let base = mix([70, 99, 145], [17, 40, 78], y - 103, 55);
            self.block(0, y, W, 1, base);
            for j in 0..15 {
                let x = (y * 17 + j * 43 + t / (2 + j % 3)) % W;
                self.block(x, y, 2 + j % 9, 1, mix(base, MINT, j % 3, 10));
            }
            if y % 3 != 0 {
                let glint = (y * y * 7) % 18;
                for x in [88, 244] {
                    let center = x - 13 + wave(t + y * 19, 40) / 2;
                    let highlight = if x == 88 { CREAM } else { GOLD };
                    let strength = if x == 244 && pulse(t) {
                        95
                    } else {
                        75 - (y - 103)
                    };
                    self.block(center, y, glint + 4, 1, mix(base, highlight, strength, 100));
                    self.block(
                        center - glint,
                        y,
                        glint / 2,
                        1,
                        mix(base, highlight, strength / 2, 100),
                    );
                }
            }
        }
        let x = 25 + t;
        let y = 131 + wave(t, 20) / 9;
        for i in 0..4 {
            self.block(
                x - 40 - i * 4 + wave(t, 6),
                y + 3 + i,
                51 - i * 6,
                1,
                [80, 148, 183],
            );
            self.block(x - 25 + i, y + i, 46 - i * 3, 1, DARK);
        }
        self.block(x - 24, y, 42, 1, RED);
        self.block(x - 2, y - 29, 1, 29, DARK);
        for i in 0..22 {
            let w = i * 3 / 4 + 1;
            self.block(
                x - 3 - w,
                y + i - 25,
                w,
                1,
                if i < 15 { CREAM } else { GOLD },
            );
            self.block(x, y + i - 24, 1 + i / 2, 1, [127, 207, 220]);
        }
        self.block(x - 8, y - 29, 7, 3, RED);
    }

    fn pier(&mut self, t: i32) {
        // The foreground cat watches the boat from the pier.
        self.block(0, 152, 100, 8, DARK);
        self.block(0, 152, 100, 2, [113, 92, 123]);
        for i in 0..5 {
            self.block(i * 19, 158, 7, 17, DARK);
        }
        for i in [3, 25, 86] {
            self.block(i, 136, 6, 24, DARK);
            self.block(i, 136, 6, 1, GOLD);
        }
        let x = 57;
        for i in 0..15 {
            self.block(
                x - 9 - i,
                147 - i * i * (3 + wave(t, 30) / 8) / 100,
                5,
                5,
                DARK,
            );
            self.block(
                x - 9 - i,
                147 - i * i * (3 + wave(t, 30) / 8) / 100,
                4,
                1,
                [166, 120, 128],
            );
        }
        self.circle(x, 142, 11, DARK);
        self.circle(x, 143, 9, [43, 42, 82]);
        self.circle(x + 2, 125, 12, DARK);
        for i in 0..9 {
            self.block(x - 9, 109 + i, 2 + i, 1, DARK);
            self.block(x + 12 - i, 109 + i, 2 + i, 1, DARK);
            self.pixel(x + 13, 109 + i, GOLD);
        }
        self.block(x + 5, 123, 2, 3, CREAM);
        self.block(x + 11, 123, 2, 3, CREAM);
        self.block(x + 7, 127, 3, 1, RED);
        self.block(x - 8, 133, 18, 3, MINT);
        for i in 0..13 {
            self.block(x - 7 - i, 133 - wave(t / 2 + i, 8) / 2, 2, 3, MINT);
        }
    }

    fn marker(&mut self, t: i32) {
        // Bright caps, eight binary cells and a progress strip. The player
        // tests recover the exact visible frame from the virtual monitor.
        self.block(0, 166, W, 14, DARK);
        self.block(8, 170, 2, 6, MINT);
        self.block(76, 170, 2, 6, MINT);
        for bit in 0..8 {
            let c = if t & (1 << bit) != 0 {
                CREAM
            } else {
                [46, 60, 92]
            };
            self.block(12 + bit * 8, 170, 6, 6, c);
        }
        self.block(88, 172, 224, 2, [46, 60, 92]);
        self.block(88, 172, (t + 1) * 224 / (RATE * SECONDS), 2, MINT);
        for i in 0..SECONDS {
            self.block(
                100 + i * 28,
                171,
                4,
                4,
                if t / RATE == i { GOLD } else { [116, 121, 165] },
            );
        }
    }

    fn draw(&mut self, t: i32) {
        self.sky(t);
        self.lighthouse(t);
        self.sea(t);
        self.pier(t);
        self.marker(t);
    }
}

// One second between reference pips. Exact integer samples, with 5 ms
// ramps and alternate left/right channels to detect mono or channel swaps.
fn sound(frame: i32, index: i32) -> [i16; 2] {
    if !pulse(frame) {
        return [0, 0];
    }
    let i = (frame % RATE - 15) * SAMPLES + index;
    let envelope = i.min(3 * SAMPLES - 1 - i).min(240);
    let sample = ((wave(i + 12, 24) - 12) * 300 * envelope / 240) as i16;
    let mut channels = [0; 2];
    channels[(frame / RATE % 2) as usize] = sample;
    channels
}

pub fn write(sound_only: bool) -> io::Result<()> {
    let output = io::stdout();
    let mut sink = io::BufWriter::new(output.lock());
    if sound_only {
        for t in 0..RATE * SECONDS {
            for sample in 0..SAMPLES {
                for channel in sound(t, sample) {
                    sink.write_all(&channel.to_le_bytes())?;
                }
            }
        }
    } else {
        let mut frame = Frame::new();
        for t in 0..RATE * SECONDS {
            frame.draw(t);
            sink.write_all(&frame.0)?;
        }
    }
    sink.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lamp_and_frame_number_agree_with_every_audio_block() {
        let mut frame = Frame::new();
        for t in 0..RATE * SECONDS {
            frame.draw(t);
            let mut code = 0;
            for bit in 0..8 {
                code |= i32::from(frame.read(15 + bit * 8, 173)[0] > 170) << bit;
            }
            assert_eq!(code, t);
            let lamp = frame.read(244, 48)[1] > 200;
            for channel in 0..2 {
                let loud = (0..SAMPLES).any(|s| sound(t, s)[channel] != 0);
                assert_eq!(loud, lamp && channel == (t / RATE % 2) as usize);
            }
        }
    }

    #[test]
    fn no_pixels_leak_across_seeks() {
        let mut frame = Frame::new();
        frame.draw(129);
        frame.draw(17);
        let mut reference = Frame::new();
        reference.draw(17);
        assert!(reference.0 == frame.0);
    }
}
