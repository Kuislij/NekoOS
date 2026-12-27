//! Plan and confirmation share the same inspection code. No network or provider search.
use crate::{cli, formats, protocol::Outcome, runtime};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fs::{File, Metadata, OpenOptions};
use std::io::Read;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

const RULES: &str = include_str!("qa-rules.tsv");
const MAX_BYTES: u64 = 64 * 1024 * 1024;
pub const HELP: &str = "neko plan [--json] -- ФАЙЛ [АРГУМЕНТЫ...]
neko launch --accept ИДЕНТИФИКАТОР -- ФАЙЛ [АРГУМЕНТЫ...]
Просмотр плана не запускает файл. Подтверждение относится к одному
конкретному плану. Пока разрешены только переносимые примеры NekoOS.";

struct Review {
    plan: Value,
    image: Vec<u8>,
    path: PathBuf,
    folder: PathBuf,
}

fn budget() -> Result<(), String> {
    // Limit only the short-lived inspection process. The launcher never
    // opens an unknown MSI database, nor passes these limits on to a game.
    for (resource, cap) in [(libc::RLIMIT_AS, 384 * 1024 * 1024), (libc::RLIMIT_CPU, 5)] {
        let mut limit = libc::rlimit {
            rlim_cur: 0,
            rlim_max: 0,
        };
        // SAFETY: Linux getrlimit/setrlimit operate on one initialized structure.
        if unsafe { libc::getrlimit(resource, &mut limit) } != 0 {
            return Err("Не удалось прочитать пределы процесса.".into());
        }
        limit.rlim_cur = limit.rlim_cur.min(cap);
        if unsafe { libc::setrlimit(resource, &limit) } != 0 {
            return Err("Не удалось ограничить чтение файла.".into());
        }
    }
    // SAFETY: standalone plan invocation, before opening any user file.
    unsafe {
        libc::alarm(12);
    }
    Ok(())
}

fn file_stamp(meta: &Metadata) -> Value {
    json!([
        meta.dev(),
        meta.ino(),
        meta.uid(),
        meta.gid(),
        meta.mode(),
        meta.len(),
        meta.ctime(),
        meta.ctime_nsec(),
        meta.mtime(),
        meta.mtime_nsec()
    ])
}

fn regular(path: &Path) -> Result<(File, Metadata), String> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW | libc::O_NOCTTY)
        .open(path)
        .map_err(|_| "Нужен доступный файл без символической ссылки.")?;
    let meta = file.metadata().map_err(|e| e.to_string())?;
    if !meta.is_file() {
        return Err("Нужен обычный файл.".into());
    }
    Ok((file, meta))
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn label(hash: &str, machine: &str) -> Option<[&'static str; 6]> {
    RULES.lines().find_map(|line| {
        let row: [&str; 6] = line.split('\t').collect::<Vec<_>>().try_into().ok()?;
        (row[0] == hash && row[1] == machine).then_some(row)
    })
}

fn inspect(path: &Path, args: &[String], launching: bool) -> Result<Review, String> {
    if args.len() > 128 || args.iter().map(|s| s.len()).sum::<usize>() > 32766 {
        return Err("Слишком много аргументов.".into());
    }
    let raw = std::path::absolute(path).map_err(|e| e.to_string())?;
    let folder = raw
        .parent()
        .ok_or("Нет рабочей папки.")?
        .canonicalize()
        .map_err(|e| e.to_string())?;
    if ["/dev", "/proc", "/sys"]
        .iter()
        .any(|d| folder.starts_with(d))
    {
        return Err("Служебные каталоги не поддерживаются.".into());
    }
    let path = folder.join(raw.file_name().ok_or("Нет имени файла.")?);
    let name = path.to_str().ok_or("Нужен путь в UTF-8.")?;
    let (mut file, meta) = regular(&path)?;
    let oversized = meta.len() > MAX_BYTES;
    let mut image = Vec::new();
    if !oversized {
        image
            .try_reserve_exact(meta.len() as usize)
            .map_err(|_| "Недостаточно памяти.")?;
        (&mut file)
            .take(MAX_BYTES + 1)
            .read_to_end(&mut image)
            .map_err(|e| e.to_string())?;
        if image.len() as u64 != meta.len() {
            return Err("Размер изменился при чтении.".into());
        }
    }
    let stamp = file_stamp(&meta);
    if stamp != file_stamp(&file.metadata().map_err(|e| e.to_string())?)
        || stamp != file_stamp(&path.symlink_metadata().map_err(|e| e.to_string())?)
    {
        return Err("Файл изменился при чтении.".into());
    }
    let hash = if oversized {
        None
    } else {
        Some(digest(&image))
    };
    let hash_text = hash.as_deref().unwrap_or("");
    if launching
        && !RULES
            .lines()
            .any(|line| line.split('\t').next() == Some(hash_text))
    {
        return Err("Для этого файла нет проверенного способа запуска.".into());
    }
    let fmt = formats::identify(&image);
    let rule = label(hash_text, fmt.machine);
    let kind = rule.map(|r| r[4]).unwrap_or(if fmt.format == "msi" {
        "installer"
    } else {
        "unknown"
    });
    let runtime = rule.map(|r| r[5]);
    let available = runtime.is_some_and(runtime::available);
    let ext = path.extension().and_then(|e| e.to_str()).unwrap_or("");
    let suffix_ok = match fmt.format {
        "pe-console" | "pe-gui" | "pe-clr" | "pe-other" | "dos-mz" | "win16-ne" => {
            ext.eq_ignore_ascii_case("exe")
        }
        "pe-dll" => ext.eq_ignore_ascii_case("dll"),
        "msi" => ext.eq_ignore_ascii_case("msi"),
        _ => false,
    };
    let folder_facts = folder.metadata().map_err(|e| e.to_string())?;
    let allowed = !oversized
        && suffix_ok
        && available
        && kind == "portable"
        && fmt.format == "pe-gui"
        && args.is_empty();
    let reason = if oversized {
        "Файл больше 64 МиБ. Заголовки и содержимое не читались."
    } else if fmt.format == "invalid" {
        "Повреждённый или неподдерживаемый заголовок."
    } else if fmt.format == "unknown" {
        "Формат файла не распознан."
    } else if !suffix_ok {
        "Тип содержимого не совпадает с расширением."
    } else if rule.is_none() {
        "Не проверено. Изолированная пробная среда пока недоступна."
    } else if !available {
        "Сборка известна. Нужная локальная среда недоступна."
    } else if kind != "portable" || !args.is_empty() {
        "Для этого действия пока доступен только просмотр плана."
    } else {
        "Совпадают содержимое, разрядность и версия среды тестового приложения NekoOS."
    };
    let profile = rule.map(|_| format!("app-{}", &digest(name.as_bytes())[..32]));
    let mut plan = json!({
        "schema": 1, "path": name, "cwd": folder, "arguments": args, "size": meta.len(),
        "sha256": hash, "identity": stamp,
        "directory": [folder_facts.dev(), folder_facts.ino(), folder_facts.uid(), folder_facts.gid(), folder_facts.mode()],
        "format": if oversized { "too-large" } else { fmt.format },
        "machine": fmt.machine, "suffix_matches": suffix_ok, "kind": kind, "verified_build": rule.is_some(),
        "name": rule.map(|r| r[2]), "version": rule.map(|r| r[3]),
        "rules": rule.map(|_| "neko-win32-1"), "runtime": runtime, "runtime_available": available,
        "requires": runtime.map(|r| [r,"ntsync-autoload-1-1","neko-win32-1"]),
        "profile": profile, "can_launch": allowed, "reason": reason, "isolated": false,
        "access": ["user-files", "Z:/", "X11", "network-as-user", "session-as-user"],
        "permission": "Программа получит доступ к файлам пользователя, сети и рабочему сеансу X11. Изоляции нет.",
        "automatic_download": false, "windows_guest": false
    });
    let approval = allowed.then(|| digest(plan.to_string().as_bytes()));
    plan["confirmation"] = json!(approval);
    Ok(Review {
        plan,
        image,
        path,
        folder,
    })
}

fn confirm(review: &Review, token: &str) -> Result<cli::Options, String> {
    let plan = &review.plan;
    if plan["can_launch"] != true || plan["confirmation"].as_str() != Some(token) {
        return Err("Файл, разрешения или среда изменились. Проверьте новый план.".into());
    }
    let text = |p: &Path| p.to_str().map(String::from).ok_or("Путь не в UTF-8.");
    cli::parse(vec![
        "run".into(),
        "--profile".into(),
        plan["profile"].as_str().ok_or("Нет профиля.")?.into(),
        "--runtime".into(),
        plan["runtime"].as_str().ok_or("Нет среды.")?.into(),
        "--cwd".into(),
        text(&review.folder)?,
        "--".into(),
        text(&review.path)?,
    ])
}

pub fn dispatch(args: &[String]) -> Result<u8, String> {
    match args {
        [cmd, json, sep, path, tail @ ..] if cmd == "plan" && json == "--json" && sep == "--" => {
            budget()?;
            println!("{}", inspect(Path::new(path), tail, false)?.plan);
            Ok(0)
        }
        [cmd, sep, path, tail @ ..] if cmd == "plan" && sep == "--" => {
            budget()?;
            let p = inspect(Path::new(path), tail, false)?.plan;
            println!(
                "{} · {} · {}",
                p["format"].as_str().unwrap(),
                p["machine"].as_str().unwrap(),
                p["kind"].as_str().unwrap()
            );
            println!("{}", p["reason"].as_str().unwrap());
            if let Some(token) = p["confirmation"].as_str() {
                println!("{}\n--accept {}", p["permission"].as_str().unwrap(), token);
            }
            Ok(0)
        }
        [cmd, option, token, sep, path, tail @ ..]
            if cmd == "launch" && option == "--accept" && sep == "--" =>
        {
            let review = inspect(Path::new(path), tail, true)?;
            let cfg = confirm(&review, token)?;
            match runtime::run_image(cfg, Some(&review.image))? {
                Outcome::Program(0) => Ok(0),
                Outcome::Program(code) => Err(format!("Программа завершилась с кодом {code}.")),
                _ => Err("Запуск не подтверждён. Проверьте доступность среды.".into()),
            }
        }
        _ => Err(HELP.into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeSet;

    #[test]
    fn rules_are_unique_and_require_the_correct_target() {
        let mut hashes = BTreeSet::new();
        for line in RULES.lines() {
            let r = line.split('\t').collect::<Vec<_>>();
            assert_eq!(r.len(), 6);
            assert!(hashes.insert(r[0]));
            assert_eq!(r[0].len(), 64);
            assert!(r[0].bytes().all(|c| c.is_ascii_hexdigit()));
            assert!(matches!(r[1], "x86" | "x64"));
            assert!(label(r[0], r[1]).is_some());
            assert!(label(r[0], "unknown").is_none());
            assert_eq!(r[5], "wine-11.18-1");
        }
        assert_eq!(hashes.len(), 10);
    }

    #[test]
    fn approval_is_scoped_to_exact_bytes_arguments_and_file_permissions() {
        let root = std::env::temp_dir().join(format!("neko-inspect-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let file = root.join("Чертёж #1.exe");
        std::fs::write(&file, b"MZ fragment").unwrap();
        let old = inspect(&file, &[], false).unwrap();
        assert_eq!(old.plan["format"], "invalid");
        assert_eq!(old.plan["can_launch"], false);
        assert!(confirm(&old, "").is_err());
        assert!(inspect(&file, &[], true).is_err());
        assert_ne!(
            old.plan,
            inspect(&file, &["".to_owned()], false).unwrap().plan
        );
        let mut mode = file.metadata().unwrap().permissions();
        use std::os::unix::fs::PermissionsExt;
        mode.set_mode(mode.mode() ^ 0o100);
        std::fs::set_permissions(&file, mode).unwrap();
        let newer = inspect(&file, &[], false).unwrap();
        assert_eq!(old.plan["sha256"], newer.plan["sha256"]);
        assert_ne!(old.plan["identity"], newer.plan["identity"]);
        std::fs::write(&file, b"MZ changed!").unwrap();
        assert_ne!(
            old.plan["sha256"],
            inspect(&file, &[], false).unwrap().plan["sha256"]
        );
        let link = root.join("link.exe");
        std::os::unix::fs::symlink(&file, &link).unwrap();
        assert!(inspect(&link, &[], false).is_err());
        assert!(inspect(&root, &[], false).is_err());
        std::fs::remove_file(link).unwrap();
        let big = File::create(&file).unwrap();
        big.set_len(MAX_BYTES + 1).unwrap();
        let limited = inspect(&file, &[], false).unwrap();
        assert!(limited.image.is_empty());
        assert_eq!(limited.plan["format"], "too-large");
        assert_eq!(limited.plan["sha256"], Value::Null);
        std::fs::remove_file(file).unwrap();
        std::fs::remove_dir(root).unwrap();
    }
}
