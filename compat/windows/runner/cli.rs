use std::collections::BTreeSet;
use std::path::PathBuf;
use std::time::Duration;

pub const HELP: &str = "\
neko run [--profile ИМЯ] [--runtime СРЕДА] [--cwd ПАПКА] [--timeout СЕКУНДЫ]
         [--status НОВЫЙ_ФАЙЛ] [--path-arg НОМЕР] [--egl-log fatal|warning|debug]
         [--] ФАЙЛ.exe [АРГУМЕНТЫ...]

Локальный экспериментальный запуск доверенного EXE. Профиль не изолирует
программу от ваших файлов, устройств или сеанса. Автоматической загрузки нет.
Аргументы после EXE передаются без оболочки. Только явно указанные --path-arg
преобразуются в пути Windows. Нумерация с 1, файл должен существовать.
--status сохраняет полный код Windows в новом файле JSON.
--runtime принимает wine (установленная проверяемая сборка), wine-11.17-1
или wine-11.18-1. Для программы .NET Framework с установленным Wine Mono
явно выберите wine-mono. У каждой среды отдельный реестр и диск C.
--egl-log warning включает сообщения Mesa EGL в stderr. По умолчанию fatal.
Статус оболочки равен младшему байту. Таймаут 124, прерывание 130,
ошибка запуска 125. Отличайте их от кодов программы по полю kind.";

#[derive(Debug)]
pub struct Options {
    pub egl_log: String,
    pub profile: Option<String>,
    pub runtime: String,
    pub cwd: PathBuf,
    pub timeout: Option<Duration>,
    pub status: Option<PathBuf>,
    pub paths: BTreeSet<usize>,
    pub exe: PathBuf,
    pub args: Vec<String>,
}

fn name_ok(value: &str) -> bool {
    (1..=48).contains(&value.len())
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

pub fn parse(input: Vec<String>) -> Result<Options, String> {
    let mut args = input.into_iter();
    if args.next().as_deref() != Some("run") {
        return Err("Ожидалась команда run.".into());
    }
    let mut named = None;
    let mut egl_log = "fatal".to_owned();
    let mut runtime = "wine".to_owned();
    let mut status = None;
    let mut cwd = PathBuf::from(".");
    let mut timeout = None;
    let mut paths = BTreeSet::new();
    let mut seen = BTreeSet::new();
    let exe = loop {
        let key = args.next().ok_or("Укажите файл EXE.")?;
        if key == "--" {
            break args.next().ok_or("Укажите файл EXE.")?;
        }
        if !key.starts_with('-') {
            break key;
        }
        if key != "--path-arg" && !seen.insert(key.clone()) {
            return Err("Повтор параметра запуска.".into());
        }
        let value = args
            .next()
            .filter(|v| !v.is_empty())
            .ok_or("Нет значения параметра.")?;
        match key.as_str() {
            "--egl-log" if matches!(value.as_str(), "fatal" | "warning" | "debug") => {
                egl_log = value
            }
            "--profile" if name_ok(&value) => named = Some(value),
            "--runtime" if runtime_ok(&value) => runtime = value,
            "--cwd" => cwd = value.into(),
            "--status" => status = Some(value.into()),
            "--timeout" => {
                let seconds = value
                    .parse::<u64>()
                    .ok()
                    .filter(|s| (1..=86400).contains(s));
                timeout = Some(Duration::from_secs(
                    seconds.ok_or("Допустимый таймаут от 1 до 86400 секунд.")?,
                ));
            }
            "--path-arg" => {
                let n = value
                    .parse::<usize>()
                    .ok()
                    .filter(|n| *n > 0)
                    .ok_or("Нумерация аргументов с 1.")?;
                if !paths.insert(n - 1) {
                    return Err("Повтор номера аргумента.".into());
                }
            }
            _ => return Err("Неизвестный параметр запуска или некорректное имя.".into()),
        }
    };
    let args: Vec<_> = args.collect();
    if exe.is_empty() || paths.iter().any(|i| *i >= args.len()) {
        return Err("Не указан EXE или выбран отсутствующий аргумент.".into());
    }
    Ok(Options {
        egl_log,
        profile: named,
        runtime,
        cwd,
        timeout,
        status,
        paths,
        exe: exe.into(),
        args,
    })
}

fn runtime_ok(value: &str) -> bool {
    name_ok(value) || matches!(value, "wine-11.17-1" | "wine-11.18-1")
}

#[cfg(test)]
mod tests {
    use super::*;
    fn options(input: &[&str]) -> Result<Options, String> {
        parse(input.iter().map(|v| (*v).to_owned()).collect())
    }

    #[test]
    fn only_parse_flags_before_the_executable() {
        let cfg = options(&[
            "run",
            "--profile",
            "cat-2",
            "--path-arg",
            "2",
            "--timeout",
            "8",
            "--",
            "-x.exe",
            "--status",
            "a b",
            "",
        ])
        .unwrap();
        assert_eq!(cfg.args, ["--status", "a b", ""]);
        assert_eq!(cfg.paths, BTreeSet::from([1]));
        assert!(cfg.status.is_none());
        assert_eq!(cfg.timeout, Some(Duration::from_secs(8)));
    }

    #[test]
    fn graphics_log_is_explicit_and_never_steals_a_child_argument() {
        let cfg = options(&["run", "a.exe", "--egl-log", "debug"]).unwrap();
        assert_eq!(cfg.egl_log, "fatal");
        assert_eq!(cfg.args, ["--egl-log", "debug"]);
        assert_eq!(
            options(&["run", "--egl-log", "warning", "b.exe"])
                .unwrap()
                .egl_log,
            "warning"
        );
        assert!(options(&["run", "--egl-log", "off", "a.exe"]).is_err());
    }

    #[test]
    fn fail_before_running_unknown_or_dangerous_options() {
        for args in [
            "run",
            "run --",
            "run --profile .. a",
            "run --profile a/b b",
            "run --timeout 0 a",
            "run --timeout 999999 a",
            "run --status a --status b c",
            "run --path-arg 0 a",
            "run --path-arg 1 a",
            "run --unknown a b",
            "run --path-arg 1 --path-arg 1 a b",
        ] {
            assert!(options(&args.split(' ').collect::<Vec<_>>()).is_err());
        }
    }
}
