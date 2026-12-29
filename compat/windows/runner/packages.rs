//! QA releases are matched by content against a root-owned catalog. No
//! download URL or executable command can be supplied by an input file.
use crate::{formats, runtime, store::*};
use serde_json::{Value, json};
use std::fs;
use std::os::fd::AsRawFd;
use std::os::unix::fs::MetadataExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub const RESERVE: u64 = 1400 * 1024 * 1024;
pub const RUNTIME: &str = "wine-11.18-1";
const FILES: [&str; 3] = ["NekoPad.exe", "Start.exe", "NekoSupport.dll"];
pub const EDITED: &str = "NekoOS • Привет, мир! — изменено в NekoPad";
pub const ORIGINAL: &str = "NekoOS • Привет, мир!";

pub fn metadata_ok(spec: &Value) -> bool {
    spec["size"].as_u64().is_some_and(|s| s > 0 && s <= MAX)
        && spec["sha256"].as_str().is_some_and(|h| {
            h.len() == 64
                && h.bytes()
                    .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
        })
}

fn reviewed(v: &Value) -> Result<()> {
    let bad = "Повреждён каталог тестовых пакетов.";
    let id = v["id"].as_str().ok_or(bad)?;
    let ver = v["version"].as_str().ok_or(bad)?;
    let x64 = id == "neko-pad-x64";
    let arch = if x64 { "x64" } else { "x86" };
    let n = if ver == "1.0" { 1 } else { 2 };
    let files = v["files"].as_object().ok_or(bad)?;
    let count = if x64 { 3 } else { 1 };
    ensure(
        valid_version(id, ver)
            && v["arch"] == arch
            && v["publisher"] == "NekoOS QA"
            && v["runtime"] == RUNTIME
            && v["license"] == "NekoOS QA"
            && metadata_ok(&v["msi"])
            && v["msi"]["name"] == format!("Pad-{arch}-{n}.msi")
            && (if x64 {
                metadata_ok(&v["setup"]) && v["setup"]["name"] == format!("Setup{n}.exe")
            } else {
                v.get("setup").is_none()
            })
            && files.len() == count
            && FILES[..count]
                .iter()
                .all(|file| metadata_ok(&v["files"][*file])),
        bad,
    )
}

pub fn catalog() -> Result<Vec<Value>> {
    let data: Value = serde_json::from_slice(&read(&trusted("catalog.json")?, 65536)?)?;
    let releases = data["releases"]
        .as_array()
        .ok_or("Нет тестовых выпусков.")?;
    ensure(
        data["schema"] == 1 && releases.len() == 3,
        "Неверная версия каталога.",
    )?;
    let mut keys = std::collections::BTreeSet::new();
    let mut hashes = std::collections::BTreeSet::new();
    for row in releases {
        reviewed(row)?;
        ensure(
            keys.insert((row["id"].as_str(), row["version"].as_str())),
            "Повтор выпуска.",
        )?;
        for spec in [row.get("setup"), row.get("msi")].into_iter().flatten() {
            ensure(
                hashes.insert(spec["sha256"].as_str()),
                "Повтор установщика.",
            )?;
        }
    }
    Ok(releases.clone())
}

pub fn release(id: &str, ver: &str) -> Result<Value> {
    catalog()?
        .into_iter()
        .find(|r| r["id"] == id && r["version"] == ver)
        .ok_or_else(|| "Версии нет в каталоге.".into())
}

pub fn agrees(data: &[u8], spec: &Value) -> bool {
    data.len() as u64 == spec["size"].as_u64().unwrap_or(0) && spec["sha256"] == hash(data)
}

pub fn matches_file(path: &Path, spec: &Value) -> bool {
    metadata_ok(spec)
        && path
            .symlink_metadata()
            .is_ok_and(|m| m.is_file() && m.nlink() == 1)
        && read(path, MAX).is_ok_and(|d| agrees(&d, spec))
}

pub fn verified_folder(path: &Path, record: &Value) -> bool {
    if !path.is_dir() || path.canonicalize().as_deref().ok() != Some(path) {
        return false;
    }
    let Some(files) = record["files"].as_object() else {
        return false;
    };
    if fs::read_dir(path).map(|d| d.take(8).count()).ok() != Some(files.len()) {
        return false;
    }
    files
        .iter()
        .all(|(name, spec)| matches_file(&path.join(name), spec))
}

pub struct Input {
    pub record: Value,
    pub source: Vec<u8>,
    pub kind: String,
    pub stamp: Value,
}
impl Input {
    pub fn from_file(path: &Path) -> Result<Self> {
        let absolute = std::path::absolute(path)?;
        ensure(
            absolute.canonicalize()? == absolute && absolute.to_str().is_some(),
            "Выберите файл без символических ссылок.",
        )?;
        let source = read(&absolute, MAX)?;
        let digest = hash(&source);
        let suffix = path
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or_default()
            .to_ascii_lowercase();
        let kind = match suffix.as_str() {
            "exe" => "setup",
            "msi" => "msi",
            _ => return Err("Выберите EXE или MSI.".into()),
        };
        // Check the allowlist before looking inside any supplied MSI.
        let record = catalog()?
            .into_iter()
            .find(|r| r[kind]["sha256"] == digest && agrees(&source, &r[kind]))
            .ok_or("Сборка отсутствует в проверенном каталоге. Установка недоступна.")?;
        let fmt = formats::identify(&source);
        ensure(
            record["arch"] == fmt.machine
                && fmt.format == if kind == "setup" { "pe-gui" } else { "msi" },
            "Разрядность или формат отличаются от плана.",
        )?;
        let m = absolute.symlink_metadata()?;
        let stamp = json!([
            absolute,
            digest,
            m.dev(),
            m.ino(),
            m.ctime(),
            m.ctime_nsec(),
            m.mode()
        ]);
        Ok(Self {
            record,
            source,
            kind: suffix,
            stamp,
        })
    }

    fn dependencies(&self) -> Vec<(&str, &Value)> {
        let mut deps = vec![];
        if self.kind == "exe" {
            deps.push((
                self.record["msi"]["name"].as_str().unwrap(),
                &self.record["msi"],
            ));
        }
        if self.record["arch"] == "x64" {
            deps.push(("NekoSupport.dll", &self.record["files"]["NekoSupport.dll"]));
        }
        deps
    }

    pub fn requirements(&self, store: &Store) -> Result<Value> {
        let base = if exists(&store.root)? {
            &store.root
        } else {
            &store.home
        };
        let available = free(base)?;
        let mut bytes = 0;
        let mut entries = vec![];
        let mut consent = Value::Null;
        for (name, spec) in self.dependencies() {
            let cached = matches_file(&cache(store, spec)?, spec);
            let size = spec["size"].as_u64().unwrap();
            if !cached {
                bytes += size;
                if name == "NekoSupport.dll" {
                    consent = json!({"name":name,"sha256":spec["sha256"],
                        "notice":"Разрешить загрузку тестовой библиотеки NekoSupport.dll из локального комплекта NekoOS QA? Она будет доступна только в папке программы."});
                }
            }
            entries.push(json!({"name":name,"sha256":spec["sha256"],"size":size,"cached":cached,
                              "architecture":self.record["arch"],"publisher":"NekoOS QA","license":"NekoOS QA"}));
        }
        let installed: u64 = self.record["files"]
            .as_object()
            .unwrap()
            .values()
            .map(|s| s["size"].as_u64().unwrap())
            .sum();
        let need = RESERVE
            + installed
            + bytes
            + self.source.len() as u64
            + self.record["msi"]["size"].as_u64().unwrap();
        let runtime = runtime::available(RUNTIME);
        Ok(
            json!({"program_bytes":installed,"download_bytes":bytes,"required_bytes":need,"free_bytes":available,
                  "components":entries,"runtime":RUNTIME,"runtime_available":runtime,
                  "space_ok":available>=need,"origin":"NekoOS QA · локальный HTTPS",
                  "license_action":if consent.is_null(){"included"}else{"review-component"},"consent":consent,
                  "access":["private-display","private-application-documents"],"remote":false,
                  "network_for_application":false,"windows_guest":false}),
        )
    }
    pub fn stage(&self, store: &Store, requirements: &Value) -> Result<()> {
        let stage = store.root.join("stage");
        let media = stage.join("media");
        directory(&media)?;
        directory(&stage.join("output"))?;
        create(&media.join("NekoTest.id"), b"NekoOS QA")?;
        for (i, (name, spec)) in self.dependencies().into_iter().enumerate() {
            let approved = &requirements["components"][i];
            ensure(
                approved["name"] == name && approved["sha256"] == spec["sha256"],
                "Изменился список загрузок.",
            )?;
            fetch(store, name, spec, approved["cached"] == false)?;
        }
        if self.kind == "exe" {
            create(&media.join("Setup.exe"), &self.source)?;
            let child = read(&cache(store, &self.record["msi"])?, MAX)?;
            ensure(
                agrees(&child, &self.record["msi"]),
                "Дочерний MSI изменился.",
            )?;
            create(&media.join("Program.msi"), &child)?;
        } else {
            create(&media.join("Program.msi"), &self.source)?;
        }
        Ok(())
    }
}

fn cache(store: &Store, spec: &Value) -> Result<PathBuf> {
    ensure(metadata_ok(spec), "Некорректная запись кэша.")?;
    Ok(store
        .root
        .join("cache")
        .join(spec["sha256"].as_str().unwrap()))
}

fn fetch(store: &Store, name: &str, spec: &Value, allow_download: bool) -> Result<()> {
    let path = cache(store, spec)?;
    if matches_file(&path, spec) {
        return Ok(());
    }
    ensure(
        allow_download,
        "Изменился кэш. Подтвердите новый объём загрузки.",
    )?;
    ensure(
        matches!(name, "NekoSupport.dll" | "Pad-x64-1.msi" | "Pad-x64-2.msi"),
        "Неизвестный компонент.",
    )?;
    let file = store.root.join("stage/download.part");
    let ca = trusted("qa.crt")?;
    let url = format!("https://127.0.0.1:28443/{name}");
    let size = spec["size"].as_u64().unwrap();
    let stream = fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .open(&file)?;
    eprintln!("neko-setup download {name}");
    let status = Command::new("/usr/bin/curl")
        .env_clear()
        .args([
            "-q",
            "--silent",
            "--fail",
            "--proto",
            "=https",
            "--connect-timeout",
            "8",
            "--max-time",
            "40",
            "--max-filesize",
            &size.to_string(),
            "--cacert",
        ])
        .arg(ca)
        .arg("--")
        .arg(url)
        .stdin(Stdio::null())
        .stdout(stream)
        .status()?;
    ensure(
        status.success(),
        "Не удалось скачать компонент через HTTPS. Повторите подготовку.",
    )?;
    ensure(
        matches_file(&file, spec),
        "Размер или SHA-256 компонента не совпадает. Установка остановлена.",
    )?;
    sync(&file)?;
    if exists(&path)? {
        discard(&path)?;
    }
    fs::rename(&file, &path)?;
    sync(path.parent().unwrap())
}

pub fn complete(store: &Store, record: &Value) -> Result<()> {
    let output = store.root.join("stage/output");
    if record["arch"] == "x64" {
        let spec = &record["files"]["NekoSupport.dll"];
        let data = read(&cache(store, spec)?, MAX)?;
        ensure(agrees(&data, spec), "Библиотека изменилась.")?;
        create(&output.join("NekoSupport.dll"), &data)?;
    }
    ensure(
        verified_folder(&output, record),
        "Неполная установка. Сверьте файлы MSI.",
    )?;
    for entry in fs::read_dir(output)? {
        sync(&entry?.path())?;
    }
    Ok(())
}

pub fn documents(dir: &Path, example: &str) -> Result<()> {
    directory(dir)?;
    directory(&dir.join("Мои проекты"))?;
    for (name, text) in [
        (".neko-test-root", "NekoOS QA 1"),
        ("Мои проекты/Тест 01.txt", example),
    ] {
        let path = dir.join(name);
        if !exists(&path)? {
            create(&path, text.as_bytes())?;
        }
        let m = path.symlink_metadata()?;
        ensure(
            m.is_file() && m.nlink() == 1 && m.uid() == uid(),
            "Документ не является личным файлом.",
        )?;
    }
    Ok(())
}

pub fn run(store: &Store, guard: &fs::File, version: &str, phase: &str) -> Result<u32> {
    ensure(
        valid_version(&store.id, version) && matches!(phase, "msi" | "exe" | "verify" | "open"),
        "Неверная стадия запуска.",
    )?;
    if phase == "msi" {
        trusted("MsiHost.exe")?;
    }
    eprintln!("neko-setup {phase}");
    let rc = supervise(&store.home, guard, phase, &store.id, version)?;
    ensure(
        rc == 0 || (matches!(phase, "exe" | "msi") && matches!(rc, 1223 | 3010)),
        "Неожиданный код завершения.",
    )?;
    Ok(rc)
}

pub fn supervise(
    home: &Path,
    guard: &fs::File,
    phase: &str,
    id: &str,
    version: &str,
) -> Result<u32> {
    ensure(
        runtime::available(RUNTIME),
        "Проверенная версия Wine недоступна.",
    )?;
    let helper = trusted("session.py")?;
    trusted("boundary.py")?;
    let mut cmd = Command::new("/usr/bin/python3");
    cmd.env_clear()
        .env("PATH", "/usr/bin")
        .env("LC_ALL", "C.UTF-8")
        .env("HOME", home);
    for name in ["DISPLAY", "XAUTHORITY"] {
        if let Some(value) = std::env::var_os(name) {
            cmd.env(name, value);
        }
    }
    let fd = guard.as_raw_fd();
    // Keep the lock in the trusted supervisor until the nested display and
    // temporary Wine prefix are gone, even if the caller is interrupted.
    // SAFETY: fcntl is async-signal-safe. Only the child changes its FD flags.
    unsafe {
        cmd.pre_exec(move || {
            if libc::fcntl(fd, libc::F_SETFD, 0) == -1 {
                return Err(std::io::Error::last_os_error());
            }
            Ok(())
        });
    }
    let out = cmd
        .args(["-IBS"])
        .arg(helper)
        .args([phase, id, version])
        .arg(std::process::id().to_string())
        .arg(fd.to_string())
        .stdin(Stdio::null())
        .stderr(Stdio::inherit())
        .output()?;
    ensure(
        out.status.success(),
        "Операция в отдельном сеансе не завершена.",
    )?;
    let rc = std::str::from_utf8(&out.stdout)?.trim().parse::<u32>()?;
    Ok(rc)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn record() -> Value {
        let file = json!({"sha256":hash(b"payload"),"size":7});
        json!({"arch":"x64","version":"1.0","id":"neko-pad-x64","license":"NekoOS QA",
            "publisher":"NekoOS QA","runtime":RUNTIME,"msi":{"name":"Pad-x64-1.msi","size":4,"sha256":hash(b"test")},
            "setup":{"name":"Setup1.exe","size":5,"sha256":hash(b"setup")},
            "files":{"NekoPad.exe":file,"Start.exe":file,"NekoSupport.dll":file}})
    }

    #[test]
    fn reviewed_names_architecture_and_rights_are_fixed() {
        let good = record();
        reviewed(&good).unwrap();
        for (field, bad) in [
            ("/arch", json!("x86")),
            ("/version", json!("1.3")),
            ("/id", json!("other")),
            ("/license", json!("other")),
            ("/runtime", json!("wine-latest")),
            ("/publisher", json!("Unknown")),
            ("/msi/name", json!("../other")),
            ("/msi/size", json!(0)),
            ("/files/Start.exe/sha256", json!("../other")),
            ("/setup/size", json!(MAX + 1)),
            ("/setup/name", json!("Setup2.exe")),
        ] {
            let mut item = good.clone();
            *item.pointer_mut(field).unwrap() = bad;
            assert!(reviewed(&item).is_err(), "{field}");
        }
        let mut extra = good;
        extra["files"]["x.dll"] = extra["files"]["Start.exe"].clone();
        assert!(reviewed(&extra).is_err());
    }

    #[test]
    fn local_msi_never_adds_a_second_msi_download() {
        let mut source = Input {
            record: record(),
            source: vec![],
            kind: "exe".into(),
            stamp: Value::Null,
        };
        let deps = |i: &Input| {
            i.dependencies()
                .iter()
                .map(|(name, _)| name.to_string())
                .collect::<Vec<_>>()
        };
        assert_eq!(deps(&source), ["Pad-x64-1.msi", "NekoSupport.dll"]);
        source.kind = "msi".into();
        assert_eq!(deps(&source), ["NekoSupport.dll"]);
        source.record["arch"] = json!("x86");
        assert!(deps(&source).is_empty());
        assert!(!agrees(b"changed", &source.record["files"]["Start.exe"]));
        assert!(agrees(b"payload", &source.record["files"]["Start.exe"]));
    }
}
