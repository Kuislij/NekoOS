//! On-demand bounded rendering measurement. One process and one API per attempt.
mod draw;
mod gpu;
mod sdl;
mod usage;

use sdl::{Input, Window};
use std::time::{Duration, Instant};
type Checked<T> = Result<T, &'static str>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Api {
    Gl,
    Vk,
}
impl Api {
    fn name(self) -> &'static str {
        match self {
            Self::Gl => "opengl",
            Self::Vk => "vulkan",
        }
    }
    fn label(self) -> &'static str {
        match self {
            Self::Gl => "OpenGL",
            Self::Vk => "Vulkan",
        }
    }
}
const BEFORE: (i32, i32) = (448, 252);
const AFTER: (i32, i32) = (576, 324);
const WARM: i32 = 30;
const FRAMES: i32 = 120;

fn input(window: &Window, auto: bool) -> Checked<&'static str> {
    if auto {
        window.automate()?
    }
    let start = Instant::now();
    loop {
        for event in window.events() {
            match event {
                Input::Quit => return Err("cancelled"),
                Input::Space => return Ok(if auto { "synthetic" } else { "keyboard" }),
                Input::Click if !auto => return Ok("pointer"),
                _ => (),
            }
        }
        if start.elapsed() > Duration::from_secs(if auto { 3 } else { 40 }) {
            return Err("input-timeout");
        }
        std::thread::sleep(Duration::from_millis(8));
    }
}

fn resized(window: &Window) -> Checked<()> {
    // Drain any events left by creation before counting the requested resize.
    check_events(window)?;
    if window.size()? != BEFORE {
        return Err("initial-size");
    }
    window.resize()?;
    let start = Instant::now();
    let mut event_seen = false;
    while start.elapsed() < Duration::from_secs(5) {
        for event in window.events() {
            match event {
                Input::Quit => return Err("cancelled"),
                Input::Size => event_seen = true,
                _ => (),
            }
        }
        if event_seen && window.size()? == AFTER {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    Err("resize-timeout")
}

fn check_events(window: &Window) -> Checked<()> {
    for event in window.events() {
        if event == Input::Quit {
            return Err("cancelled");
        }
    }
    Ok(())
}

fn frame(window: &Window, api: Api, n: i32) -> Checked<()> {
    check_events(window)?;
    if window.size()? != AFTER {
        return Err("size-changed");
    }
    draw::paint(window, api, AFTER, n, true, false)?;
    window.present()
}

// One tab-separated record. The collector strips identifiers before exporting diagnostics.
fn field(raw: &str) -> String {
    raw.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .filter(|c| c.is_ascii_graphic() || *c == ' ')
        .take(180)
        .collect()
}

fn run(api: Api, auto: bool) -> Checked<()> {
    sdl::disable_core_dumps()?;
    let launched = Instant::now();
    let window = Window::open(api)?;
    let title = format!("NekoOS   ·   {}   ·   {} бит", api.label(), usize::BITS);
    window.title(&format!("{title}   ·   Нажмите пробел или щёлкните в окне"))?;
    check_events(&window)?;
    if window.size()? != BEFORE {
        return Err("initial-size");
    }
    draw::paint(&window, api, BEFORE, 0, false, false)?;
    window.present()?;
    let first = launched.elapsed().as_micros();
    draw::paint(&window, api, BEFORE, 0, false, true)?;
    window.present()?;
    let adapter = gpu::current(&window, api)?;
    let video = window.video_driver()?;
    let vsync = window.vsync()?;
    let source = input(&window, auto)?;
    window.title(&format!("{title}   ·   Проверяем кадры"))?;
    resized(&window)?;
    // Let the new swapchain settle before the second readback.
    frame(&window, api, 0)?;
    draw::paint(&window, api, AFTER, 0, true, true)?;
    window.present()?;
    for n in 0..WARM {
        frame(&window, api, n)?;
    }
    let mut times = Vec::with_capacity(FRAMES as usize);
    let counters = usage::Sample::take();
    let cpu = sdl::cpu_us()?;
    let start = Instant::now();
    let mut prev = start;
    for n in 0..FRAMES {
        frame(&window, api, n)?;
        let now = Instant::now();
        times.push(now.duration_since(prev).as_nanos());
        prev = now;
    }
    let elapsed = prev.duration_since(start).as_nanos();
    let used = sdl::cpu_us()?.checked_sub(cpu).ok_or("cpu-clock")?;
    let after = usage::Sample::take();
    draw::paint(&window, api, AFTER, FRAMES - 1, true, true)?;
    window.present()?;
    if window.size()? != AFTER || gpu::current(&window, api)? != adapter || window.vsync()? != vsync
    {
        return Err("adapter-changed");
    }
    let (driver, active) = counters
        .matched(&after, adapter.pci)
        .unwrap_or(("-".into(), 0));
    let pci = adapter
        .pci
        .map(|(v, d)| format!("{v:04x}:{d:04x}"))
        .unwrap_or("-".into());
    let samples = times
        .iter()
        .map(|t| t.to_string())
        .collect::<Vec<_>>()
        .join(",");
    println!("scene1\t{}\t{}\t{}\t{}\t{}\t{}\t{}\t{pci}\t{driver}\t{active}\t{source}\t{vsync}\t{first}\t{used}\t{elapsed}\t{samples}",usize::BITS,api.name(),window.version(),field(&video),field(&adapter.name),field(&adapter.version),adapter.class);
    Ok(())
}

pub fn main(args: &[std::ffi::OsString]) -> i32 {
    let api = match args.get(1).and_then(|s| s.to_str()) {
        Some("opengl") => Api::Gl,
        Some("vulkan") => Api::Vk,
        _ => return 2,
    };
    let auto = match args.get(2).and_then(|s| s.to_str()) {
        Some("--auto") if args.len() == 3 => true,
        Some("--interactive") if args.len() == 3 => false,
        _ => return 2,
    };
    // Crash dumps and shader caches are not useful for this short test.
    std::env::set_var("MESA_SHADER_CACHE_DISABLE", "true");
    std::env::set_var("__GL_SHADER_DISK_CACHE", "0");
    match run(api, auto) {
        Ok(()) => 0,
        Err(reason) => {
            println!("error1\t{}\t{}\t{reason}", usize::BITS, api.name());
            1
        }
    }
}
