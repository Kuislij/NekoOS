//! Read a bounded per-frame MangoHud 0.8.4 CSV from stdin. No launcher, path or network access.
use std::io::{self, Read};
use std::process::ExitCode;

const LIMIT: usize = 16 * 1024 * 1024;
const SYSTEM: &str = "os,cpu,gpu,ram,kernel,driver,cpuscheduler";
const METRICS: &str = "fps,frametime,cpu_load,cpu_power,gpu_load,cpu_temp,gpu_temp,gpu_core_clock,gpu_mem_clock,gpu_vram_used,gpu_power,ram_used,swap_used,process_rss,cpu_mhz,elapsed";

#[derive(Debug)]
struct Run {
    count: usize,
    seconds: f64,
    fps: f64,
    p95: f64,
    p99: f64,
    stalls: usize,
    peak_rss: f64,
    software: bool,
}

// MangoHud 0.8.4 writes unquoted system names. A virtual adapter may
// include the real host model, and a renderer may itself contain a comma.
// Use negative evidence across the line, never infer a physical device.
fn software_or_unsupported(system: &str) -> Result<bool, &'static str> {
    let lower = system.to_lowercase();
    let contains = |names: &[&str]| names.iter().any(|name| lower.contains(name));
    if contains(&[
        "llvmpipe",
        "lavapipe",
        "softpipe",
        "swiftshader",
        "software rasterizer",
        "software renderer",
        "microsoft basic render driver",
    ]) {
        // Retain CPU measurements for local diagnostics. The comparison
        // rejects them explicitly, even on a VM or with a real host GPU.
        return Ok(true);
    }
    if contains(&[
        "virgl",
        "virtio",
        "venus (",
        "venus(",
        "svga3d",
        "vmware",
        "virtualbox",
        "vbox",
        "parallels",
        "virtual gpu",
        "hyper-v",
        "qxl",
        "wsl2",
        "wslg",
        "d3d12",
        "dozen (",
    ]) {
        return Err("virtual");
    }
    // A blank, ambiguous or placeholder adapter cannot establish that two
    // traces even describe the same setup. Do not guess column boundaries.
    if lower.matches(',').count() != 6
        || matches!(
            lower.split(',').nth(2).unwrap_or_default().trim(),
            "" | "-" | "?" | "unknown" | "none" | "n/a" | "null" | "not available"
        )
    {
        return Err("adapter");
    }
    Ok(false)
}

fn parse(csv: &str) -> Result<Run, &'static str> {
    if csv.len() > LIMIT || !csv.ends_with('\n') {
        return Err("size");
    }
    let mut lines = csv.lines();
    if lines.next() != Some(SYSTEM) {
        return Err("format");
    }
    let system = lines.next().ok_or("format")?;
    if system.len() > 4096
        || system.chars().any(char::is_control)
        || system.matches(',').count() < 6
        || lines.next() != Some(METRICS)
    {
        return Err("format");
    }
    let software = software_or_unsupported(system)?;
    let mut frames = Vec::new();
    let mut peak_rss = 0.0_f64;
    let mut first = 0_u64;
    let mut last = 0_u64;
    let mut total = 0.0;
    for row in lines {
        if row.len() > 1024 || frames.len() >= 120_000 {
            return Err("size");
        }
        let mut columns = row.split(',');
        let mut numbers = [0.0_f64; 15];
        for value in &mut numbers {
            *value = columns
                .next()
                .ok_or("format")?
                .parse()
                .map_err(|_| "number")?;
            if !value.is_finite() {
                return Err("number");
            }
        }
        let stamp: u64 = columns
            .next()
            .ok_or("format")?
            .parse()
            .map_err(|_| "number")?;
        if columns.next().is_some() {
            return Err("format");
        }
        if frames.is_empty() {
            first = stamp;
        } else if stamp <= last {
            return Err("time");
        }
        last = stamp;
        let ms = numbers[1];
        if !(0.01..=60_000.0).contains(&ms) || !(0.0..=16384.0).contains(&numbers[13]) {
            return Err("number");
        }
        frames.push(ms);
        total += ms;
        peak_rss = peak_rss.max(numbers[13]);
    }
    let elapsed = (last - first) as f64 / 1e6;
    if frames.len() < 120 || elapsed < 30_000.0 {
        return Err("short");
    }
    // Timestamp 0 is attached to the *end* of the first frame. Reject periodic
    // samples and incomplete logs instead of inventing the missing frames.
    if ((total - frames[0]) - elapsed).abs() > elapsed * 0.03 {
        return Err("sampling");
    }
    frames.sort_unstable_by(f64::total_cmp);
    let count = frames.len();
    let percentile = |p| frames[(p * count + 99) / 100 - 1];
    Ok(Run {
        count,
        seconds: total / 1000.0,
        fps: count as f64 * 1000.0 / total,
        p95: percentile(95),
        p99: percentile(99),
        stalls: frames.iter().filter(|&&ms| ms > 50.0).count(),
        peak_rss,
        software,
    })
}

fn main() -> ExitCode {
    let mut csv = String::new();
    if io::stdin()
        .take(LIMIT as u64 + 1)
        .read_to_string(&mut csv)
        .is_err()
    {
        eprintln!("input");
        return ExitCode::FAILURE;
    }
    match parse(&csv) {
        Ok(r) => {
            // Only finite numeric aggregates and a negative signal. The absence
            // of a software renderer name does not prove hardware acceleration.
            println!(
                concat!(
                    "{{\"frames\":{},\"seconds\":{:.3},\"fps\":{:.3},",
                    "\"p95_ms\":{:.3},\"p99_ms\":{:.3},\"over50\":{},",
                    "\"peak_rss_gib\":{:.3},\"software\":{}}}"
                ),
                r.count, r.seconds, r.fps, r.p95, r.p99, r.stalls, r.peak_rss, r.software
            );
            ExitCode::SUCCESS
        }
        Err(code) => {
            eprintln!("{code}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn log(n: u64, step: u64) -> String {
        let mut text = format!("{SYSTEM}\nos,cpu,gpu,4G,kernel,driver,default\n{METRICS}\n");
        for i in 1..=n {
            let t = step * i;
            text.push_str(&format!("60,20,1,0,9,0,0,0,0,0,0,5,0,0.5,999,{t}\n"));
        }
        text
    }

    #[test]
    fn aggregate_actual_intervals_instead_of_displayed_fps() {
        let mut sample = log(1600, 20_000_000);
        for i in 1..=20 {
            let t = 32_000_000_000_u64 + i * 70_000_000;
            sample.push_str(&format!("60,70,1,0,9,0,0,0,0,0,0,5,0,1.5,999,{t}\n"));
        }
        let run = parse(&sample).unwrap();
        assert_eq!((run.p95, run.p99, run.stalls), (20.0, 70.0, 20));
        assert_eq!(run.peak_rss, 1.5);
        assert!((run.fps - 1620.0 / 33.4).abs() < 0.001);
        assert!(!run.software);
        assert!(
            parse(&sample.replace("gpu,4G", "llvmpipe,4G"))
                .unwrap()
                .software
        );
    }

    #[test]
    fn separate_virtual_paths_from_software_and_local_candidates() {
        let data = log(1600, 20_000_000);
        for name in [
            "virgl (D3D12 (NVIDIA GeForce RTX 3050 Laptop GPU))",
            "Virtio-GPU",
            "Venus (Intel UHD Graphics)",
            "SVGA3D; build: RELEASE;",
            "VMware Virtual GPU",
            "VirtualBox",
            "QXL",
            "D3D12 (INTEL)",
            "Dozen (NVIDIA)",
        ] {
            let input = data.replace(",gpu,4G", &format!(",{name},4G"));
            assert_eq!(parse(&input).unwrap_err(), "virtual");
        }
        let wsl = data.replace("4G,kernel", "4G,6.6.87.2-microsoft-standard-WSL2");
        assert_eq!(parse(&wsl).unwrap_err(), "virtual");
        let cpu = wsl.replace(",gpu,4G", ",llvmpipe (LLVM 22.1, 256 bits),4G");
        assert!(parse(&cpu).unwrap().software);
        for name in ["", "UNKNOWN", " - ", "N/A", "Intel, AMD"] {
            let input = data.replace(",gpu,4G", &format!(",{name},4G"));
            assert_eq!(parse(&input).unwrap_err(), "adapter");
        }
        for name in ["Intel UHD", "NVIDIA GeForce RTX", "AMD Radeon (RADV)"] {
            let input = data.replace(",gpu,4G", &format!(",{name},4G"));
            assert!(!parse(&input).unwrap().software);
        }
    }

    #[test]
    fn reject_summary_short_periodic_and_out_of_order() {
        assert_eq!(parse("fps,avg,min\n40,50,10\n").unwrap_err(), "format");
        assert_eq!(parse(&log(120, 20_000_000)).unwrap_err(), "short");
        assert_eq!(parse(&log(400, 100_000_000)).unwrap_err(), "sampling");
        assert_eq!(parse(&log(3, 0)).unwrap_err(), "time");
    }

    #[test]
    fn reject_invalid_numeric_fields_and_truncation() {
        let sample = log(1, 20_000_000);
        for value in ["NaN", "inf", "1e400", "-1", "0"] {
            assert_eq!(
                parse(&sample.replace(",20,", &format!(",{value},"))).unwrap_err(),
                "number"
            );
        }
        assert_eq!(parse(sample.trim_end()).unwrap_err(), "size");
        assert_eq!(
            parse(&sample.replace(",999,", ",0,999,")).unwrap_err(),
            "format"
        );
    }
}
