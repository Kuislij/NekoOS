//! On-demand observations of the focused local X11 window. A launch
//! request, completed presentations and per-client GPU activity are
//! independent. No frame rate or renderer attribution is inferred here.
mod client;
mod x11;

use super::{nvidia::Monitor, sdl, usage::Counter, Checked};
use client::Client;
use std::path::Path;
use std::time::{Duration, Instant};
use x11::Server;

extern "C" {
    fn alarm(seconds: u32) -> u32;
}

type Pci = (u16, u16);
type Drm = Result<Option<(Pci, String, Counter)>, ()>;
fn activity(drm: Drm, nvml: Option<(Pci, u32)>) -> String {
    let (card, driver, unit, count) = match (drm, nvml) {
        (Ok(None), None) => return "none - - 0".into(),
        (Ok(None), Some((id, sm))) => (id, String::from("nvidia"), "nvml-sm", u64::from(sm)),
        (Ok(Some((id, driver, counter))), other) if !other.is_some_and(|(gpu, _)| gpu != id) => {
            let (unit, count) = match counter {
                Counter::Time(time) => ("drm-ns", time),
                Counter::Xe { busy, .. } => ("xe-cycles", busy),
            };
            (id, driver, unit, count)
        }
        _ => return "uncertain - - 0".into(),
    };
    format!("{unit} {:04x}:{:04x} {driver} {count}", card.0, card.1)
}

fn watch(id: Option<&str>) -> Checked<()> {
    if let Some(app) = id {
        if app.starts_with('0')
            || !app.bytes().all(|c| c.is_ascii_digit())
            || app.parse::<u32>().is_err()
        {
            return Err("appid");
        }
    }
    sdl::disable_core_dumps()?;
    // Even a disconnected display or a stalled driver must not keep the observer running.
    unsafe {
        alarm(8);
    }
    let server = Server::open()?;
    let window = server.focus()?;
    let pid = server.owner(window)?;
    let owner = Client::from_pid(pid, id)?;
    let start = Instant::now();
    let (before, opened) = owner.gpu()?;
    let monitor = if opened { Monitor::for_window() } else { None };
    let mut events = server.subscribe(window)?;
    let now = Instant::now();
    loop {
        if server.focus()? != window {
            return Err("focus");
        }
        server.collect(&mut events)?;
        if now.elapsed() >= Duration::from_secs(2) {
            break;
        }
        std::thread::sleep(Duration::from_millis(40));
    }
    let (after, still_open) = owner.gpu()?;
    let sm = monitor
        .as_ref()
        .filter(|_| still_open)
        .and_then(|m| m.read_pid(pid).ok().flatten().map(|value| (m.pci, value)));
    if start.elapsed() > Duration::from_secs(4)
        || server.focus()? != window
        || server.owner(window)? != pid
        || Client::from_pid(pid, id)? != owner
    {
        return Err("changed");
    }
    let signal = activity(
        before.active_device(&after, Path::new("/sys/bus/pci/devices")),
        sm,
    );
    println!(
        "WINDOW1 {} {} {} {} {}",
        if id.is_some() { "steam" } else { "window" },
        owner.request,
        events.presented,
        events.updates.saturating_sub(1),
        signal
    );
    Ok(())
}

pub fn main(args: &[std::ffi::OsString]) -> i32 {
    let id = match args {
        [_] => None,
        [_, id] => Some(id.to_str().unwrap_or("")),
        _ => return 2,
    };
    match watch(id) {
        Ok(()) => 0,
        Err(reason) => {
            println!("UNAVAILABLE {reason}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn ambiguous_activity_is_never_assigned_to_the_preferred_card() {
        let nvidia = ((0x10de, 0x25a2), 47);
        let intel = ((0x8086, 0x46a6), "i915".into(), Counter::Time(4700));
        assert_eq!(activity(Ok(None), None), "none - - 0");
        assert_eq!(
            activity(Ok(None), Some(nvidia)),
            "nvml-sm 10de:25a2 nvidia 47"
        );
        assert_eq!(
            activity(Ok(Some(intel.clone())), None),
            "drm-ns 8086:46a6 i915 4700"
        );
        assert_eq!(activity(Ok(Some(intel)), Some(nvidia)), "uncertain - - 0");
        assert_eq!(activity(Err(()), Some(nvidia)), "uncertain - - 0");
    }
}
