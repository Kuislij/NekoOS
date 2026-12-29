//! Experimental trusted-EXE launcher, Linux x86_64. No automatic associations.
mod cli;
#[cfg(feature = "planner")]
mod formats;
#[cfg(feature = "planner")]
mod game_tree;
#[cfg(feature = "planner")]
mod games;
#[cfg(feature = "planner")]
mod local;
#[cfg(all(feature = "planner", not(feature = "desktop")))]
mod packages;
#[cfg(all(feature = "planner", not(feature = "desktop")))]
mod planner;
mod protocol;
mod runtime;
#[cfg(all(feature = "planner", not(feature = "desktop")))]
mod setup;
#[cfg(feature = "planner")]
#[cfg_attr(feature = "desktop", allow(dead_code))]
mod store;

use protocol::Outcome;
use std::io::Write;
use std::process::ExitCode;

fn execute() -> Result<u8, String> {
    let args = std::env::args_os()
        .skip(1)
        .map(|s| {
            s.into_string()
                .map_err(|_| "Аргументы должны быть в UTF-8.")
        })
        .collect::<Result<Vec<_>, _>>()?;
    #[cfg(feature = "desktop")]
    match args.first().map(String::as_str) {
        Some("local") => {
            return games::dispatch(&args[1..], true).map_err(|error| error.to_string());
        }
        Some("run") if local::in_session() => {}
        _ => return Err("Откройте программу через файловый менеджер NekoOS.".into()),
    }
    if args.is_empty() || args == ["--help"] || args == ["run", "--help"] {
        println!("{}", cli::HELP);
        #[cfg(all(feature = "planner", not(feature = "desktop")))]
        println!("\n{}\n\n{}", planner::HELP, setup::HELP);
        return Ok(0);
    }
    #[cfg(all(feature = "planner", not(feature = "desktop")))]
    if matches!(args[0].as_str(), "play" | "local") {
        return games::dispatch(&args[1..], args[0] == "local").map_err(|error| error.to_string());
    }
    #[cfg(all(feature = "planner", not(feature = "desktop")))]
    if matches!(args[0].as_str(), "plan" | "launch") {
        return planner::dispatch(&args);
    }
    #[cfg(all(feature = "planner", not(feature = "desktop")))]
    if matches!(args[0].as_str(), "setup" | "app") {
        return setup::dispatch(&args).map_err(|error| error.to_string());
    }
    let cfg = cli::parse(args)?;
    let mut status = cfg
        .status
        .as_ref()
        .map(|p| runtime::new_file(p))
        .transpose()
        .map_err(|e| format!("Нужен новый файл результата ({e})."))?;
    let result = runtime::run(cfg);
    let outcome = result.as_ref().unwrap_or(&Outcome::RunnerError);
    if let Some(ref mut stream) = status {
        stream
            .write_all(outcome.json().as_bytes())
            .map_err(|e| format!("Не удалось сохранить результат ({e})."))?;
    }
    let outcome = result?;
    match outcome {
        Outcome::Program(_) => (),
        Outcome::Interrupted => eprintln!("neko: выполнение прервано."),
        Outcome::Timeout => eprintln!("neko: время выполнения истекло."),
        Outcome::Unavailable => {
            eprintln!("neko: локальная среда недоступна. Другие среды не запускаются.")
        }
        Outcome::LaunchError(n) => eprintln!("neko: Windows не запустила программу, код {n}."),
        Outcome::RunnerError => eprintln!("neko: не удалось подтвердить результат запуска."),
    }
    Ok(outcome.shell())
}

fn main() -> ExitCode {
    match execute() {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            eprintln!("neko: {error}");
            ExitCode::from(125)
        }
    }
}
