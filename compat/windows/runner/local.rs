//! Inert review of a new application. There are no catalog entries, names
//! or accepted hashes here. Classification never grants execution.
use crate::formats;
use crate::game_tree::Tree;
use crate::store::{MAX, Result, ensure, hash, trusted_file};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::io::{Cursor, Read, Seek, SeekFrom};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

#[cfg(not(feature = "desktop"))]
pub const MARKER: &[u8] = b"NekoOS offline local application test 1\n";
#[cfg(not(feature = "desktop"))]
pub const BASE: &str = ".local/share/nekoos/qa-local";
#[cfg(feature = "desktop")]
pub const MARKER: &[u8] = b"NekoOS Windows desktop 1\n";
#[cfg(feature = "desktop")]
pub const BASE: &str = ".local/share/nekoos/windows";
pub const FOLDER: &str = "Windows Apps";
pub const RESERVE: u64 = 1400 * 1024 * 1024;
pub const RUNTIME: &str = "wine-11.18-1";

pub fn trusted(name: &str) -> Result<PathBuf> {
    #[cfg(feature = "desktop")]
    let base = "/usr/local/share/nekoos/windows";
    #[cfg(not(feature = "desktop"))]
    let base = crate::store::TRUST;
    trusted_file(base, name)
}

#[cfg(feature = "desktop")]
pub fn in_session() -> bool {
    // Keep an ordinary invocation of the internal worker from accidentally
    // taking the direct Wine path. The sandbox is enforced by the parent.
    std::env::var_os("HOME").as_deref() == Some(std::ffi::OsStr::new("/home/check"))
        && std::fs::read("/run/neko-windows-session").as_deref().ok() == Some(MARKER)
        && std::fs::read_to_string("/proc/self/status")
            .is_ok_and(|s| s.lines().any(|v| v == "NoNewPrivs:\t1"))
}

pub fn supervise(
    home: &Path,
    guard: &std::fs::File,
    phase: &str,
    id: &str,
    version: &str,
) -> Result<u32> {
    use crate::runtime;
    use std::os::fd::AsRawFd;
    use std::os::unix::process::CommandExt;
    use std::process::{Command, Stdio};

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

pub struct Review {
    pub kind: &'static str,
    pub machine: &'static str,
    pub sha256: String,
    pub files: Vec<Value>,
    pub identity: String,
}

pub fn require_isolation() -> Result<()> {
    for helper in ["session.py", "boundary.py"] {
        trusted(helper)?;
    }
    for helper in [
        "/usr/bin/bwrap",
        "/usr/bin/Xephyr",
        "/usr/bin/xauth",
        "/usr/local/bin/neko-windows-open",
    ] {
        ensure(
            Path::new(helper).symlink_metadata().is_ok_and(|m| {
                m.is_file() && m.uid() == 0 && m.mode() & 0o6022 == 0 && m.mode() & 0o001 != 0
            }),
            "Изоляция недоступна. Программа не запущена.",
        )?;
    }
    Ok(())
}

fn has_elevation(data: &[u8]) -> bool {
    // Conservative hints, not an Authenticode or security verdict. The
    // namespace remains mandatory whether a manifest was found or not.
    for (offset, byte) in data.iter().enumerate() {
        let pattern = match byte.to_ascii_lowercase() {
            b'r' => "requireadministrator",
            b'h' => "highestavailable",
            b'u' => "uiaccess=",
            _ => continue,
        };
        // Bound work per match even on an all-whitespace or NUL-filled file.
        let mut tail = data[offset..]
            .iter()
            .take(128)
            .copied()
            .filter(|b| *b != 0 && !b.is_ascii_whitespace())
            .map(|b| b.to_ascii_lowercase());
        if !pattern.bytes().all(|b| tail.next() == Some(b)) {
            continue;
        }
        if !pattern.ends_with('=')
            || (matches!(tail.next(), Some(b'\'' | b'"'))
                && "true".bytes().all(|b| tail.next() == Some(b)))
        {
            return true;
        }
    }
    false
}

fn review_program(data: &[u8]) -> Result<()> {
    ensure(
        !has_elevation(data),
        "Найдена заявка повышенных прав. Запуск остановлен.",
    )?;
    // Conservative hints for direct imports only. Neither this test nor the
    // manifest filter is the isolation boundary for a running application.
    for (offset, byte) in data.iter().enumerate() {
        if *byte == b'C'
            && (data[offset..].starts_with(b"CreateServiceA\0")
                || data[offset..].starts_with(b"CreateServiceW\0")
                || data[offset..].starts_with(b"ChangeServiceConfigA\0")
                || data[offset..].starts_with(b"ChangeServiceConfigW\0"))
        {
            return Err(
                "Программа может добавлять или менять службы Windows. Запуск остановлен.".into(),
            );
        }
    }
    Ok(())
}

fn check_msi(data: &[u8]) -> Result<()> {
    use msi::Select;
    let mut pkg = msi::Package::open(Cursor::new(data))?;
    for (name, reason) in [
        (
            "ServiceInstall",
            "Установщик добавляет службу Windows. Запуск остановлен.",
        ),
        (
            "ServiceControl",
            "Установщик управляет службой Windows. Запуск остановлен.",
        ),
        (
            "MsiDriverPackages",
            "Для установки запрошен драйвер. Запуск остановлен.",
        ),
        (
            "CustomAction",
            "Дополнительные действия MSI пока не поддерживаются.",
        ),
    ] {
        if pkg.has_table(name) {
            ensure(
                pkg.select_rows(Select::table(name))?.next().is_none(),
                reason,
            )?;
        }
    }
    for (name, columns) in [
        ("Media", &["Cabinet"][..]),
        ("Property", &["Property", "Value"][..]),
        ("File", &["File", "FileName", "FileSize"][..]),
    ] {
        ensure(
            pkg.get_table(name)
                .is_some_and(|table| columns.iter().all(|c| table.has_column(c))),
            "Нет обязательных полей MSI.",
        )?;
    }
    for row in pkg.select_rows(Select::table("Property"))? {
        if row["Property"].as_str() == Some("ALLUSERS") {
            ensure(
                row["Value"]
                    .as_str()
                    .is_some_and(|v| v.is_empty() || v == "2"),
                "Установка MSI для всей системы не разрешена.",
            )?;
        }
    }
    let mut total = 0;
    let mut expected = BTreeMap::new();
    for (index, row) in pkg.select_rows(Select::table("File"))?.enumerate() {
        let id = row["File"].as_str().ok_or("Нет имени в архиве MSI.")?;
        let name = row["FileName"].as_str().ok_or("Нет целевого имени MSI.")?;
        ensure(
            !name.split('|').any(host_link),
            "В MSI есть системный компонент или ярлык.",
        )?;
        let size = row["FileSize"]
            .as_int()
            .filter(|n| *n >= 0)
            .ok_or("Неверный размер файла MSI.")? as u64;
        total += size;
        ensure(
            index < 128 && size <= MAX && total <= crate::game_tree::CAP,
            "Содержимое MSI превышает лимит отдельной папки.",
        )?;
        ensure(
            expected
                .insert(id.to_owned(), (size, name.to_ascii_lowercase()))
                .is_none(),
            "Повтор файла в MSI.",
        )?;
    }
    ensure(total > 0, "Нет устанавливаемых файлов MSI.")?;
    let mut names = Vec::new();
    for row in pkg.select_rows(Select::table("Media"))? {
        let cab = row["Cabinet"]
            .as_str()
            .and_then(|v| v.strip_prefix('#'))
            .filter(|s| !s.is_empty() && s.len() <= 62)
            .ok_or("На этом этапе нужен MSI со встроенным архивом.")?;
        ensure(names.len() < 16, "Слишком много носителей MSI.")?;
        names.push(cab.to_owned());
    }
    ensure(!names.is_empty(), "Не найден архив MSI.")?;
    for name in names {
        let mut header = [0u8; 36];
        let mut stream = pkg.read_stream(&name)?;
        stream.read_exact(&mut header)?;
        let size = u32::from_le_bytes(header[8..12].try_into()?) as usize;
        ensure(
            &header[..4] == b"MSCF"
                && (36..=data.len()).contains(&size)
                && (1..=128).contains(&u16::from_le_bytes(header[26..28].try_into()?))
                && (1..=128).contains(&u16::from_le_bytes(header[28..30].try_into()?))
                && header[30..32] == [0, 0]
                && stream.seek(SeekFrom::End(0))? == size as u64,
            "Повреждён заголовок архива MSI.",
        )?;
        stream.rewind()?;
        let mut cabinet = cab::Cabinet::new(stream)?;
        let mut parts = Vec::new();
        for folder in cabinet.folder_entries() {
            ensure(
                matches!(
                    folder.compression_type(),
                    cab::CompressionType::None | cab::CompressionType::MsZip
                ) && folder.num_data_blocks() <= 2048,
                "Неподдерживаемый тип архива MSI.",
            )?;
            for entry in folder.file_entries() {
                let (size, dest) = expected
                    .remove(entry.name())
                    .ok_or("Лишний файл в архиве MSI.")?;
                ensure(
                    size == u64::from(entry.uncompressed_size()),
                    "Неверный размер файла в архиве MSI.",
                )?;
                parts.push((entry.name().to_owned(), dest, size));
            }
        }
        // Check the actual compressed blocks in memory, without writing any
        // installer-supplied path. Match each member to exactly one File row.
        for (id, dest, size) in parts {
            let mut payload = Vec::new();
            cabinet
                .read_file(&id)?
                .take(size + 1)
                .read_to_end(&mut payload)?;
            ensure(payload.len() as u64 == size, "Повреждён файл в архиве MSI.")?;
            if payload.starts_with(b"MZ") || dest.ends_with(".manifest") {
                review_program(&payload)?;
            }
            if dest.ends_with(".exe") || dest.ends_with(".dll") {
                let info = formats::identify(&payload);
                ensure(
                    matches!(info.machine, "x86" | "x64")
                        && matches!(info.format, "pe-gui" | "pe-console" | "pe-dll"),
                    "Повреждённая или неподдерживаемая программа в MSI.",
                )?;
            }
        }
    }
    ensure(expected.is_empty(), "В архиве MSI не хватает файлов.")?;
    Ok(())
}

fn file_row(name: &str, data: Option<&[u8]>) -> Value {
    if let Some(bytes) = data {
        json!({"path":name,"size":bytes.len(),"sha256":hash(bytes)})
    } else {
        json!({"path":name,"directory":true})
    }
}

fn host_link(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    [
        ".desktop",
        ".directory",
        ".service",
        ".socket",
        ".mount",
        ".timer",
        ".sys",
        ".inf",
        ".drv",
    ]
    .iter()
    .any(|s| lower.ends_with(s))
}

pub fn saved(tree: &Tree) -> Result<Vec<Value>> {
    let mut rows = Vec::with_capacity(tree.count());
    for (name, data) in tree.entries() {
        let path = name.to_ascii_lowercase();
        if let Some(bytes) = data {
            ensure(
                !host_link(name)
                    && !bytes.starts_with(b"MZ")
                    && !bytes.starts_with(b"\x7fELF")
                    && ![
                        ".exe", ".msi", ".dll", ".com", ".bat", ".cmd", ".ps1", ".lnk", ".scr",
                    ]
                    .iter()
                    .any(|s| path.ends_with(s)),
                "Новая программа в профиле. Данные не применены.",
            )?;
        }
        rows.push(file_row(name, data))
    }
    Ok(rows)
}

pub fn inspect(tree: &Tree, entry: &str) -> Result<Review> {
    let mut main = None;
    let mut files = Vec::with_capacity(tree.count());
    for (name, data) in tree.entries() {
        // Reserved for checked profile data, never for content supplied with an application.
        #[cfg(feature = "desktop")]
        ensure(
            !name.eq_ignore_ascii_case(".neko-private-v1"),
            "В папке программы занято служебное имя .neko-private-v1.",
        )?;
        if let Some(bytes) = data {
            let lower = name.to_ascii_lowercase();
            ensure(
                !host_link(name),
                "В комплекте есть системный компонент или ярлык. Запуск остановлен.",
            )?;
            let exe = lower.ends_with(".exe");
            let msi = lower.ends_with(".msi");
            let pe = bytes.starts_with(b"MZ");
            if pe || exe || msi || lower.ends_with(".manifest") || lower.ends_with(".dll") {
                if pe || lower.ends_with(".manifest") {
                    review_program(bytes)?;
                }
                let kind = formats::identify(bytes);
                if exe || lower.ends_with(".dll") {
                    ensure(
                        matches!(kind.machine, "x86" | "x64")
                            && if exe {
                                matches!(kind.format, "pe-gui" | "pe-console")
                            } else {
                                kind.format == "pe-dll"
                            },
                        "Повреждённая или неподдерживаемая программа в комплекте.",
                    )?;
                }
                if msi {
                    ensure(
                        kind.format == "msi" && matches!(kind.machine, "x86" | "x64"),
                        "Повреждённый или неподдерживаемый MSI.",
                    )?;
                    check_msi(bytes)?;
                }
                if name == entry {
                    ensure(
                        (msi || (exe && kind.format == "pe-gui"))
                            && matches!(kind.machine, "x86" | "x64"),
                        "Выберите оконную программу Windows x86 или x64 либо MSI.",
                    )?;
                    main = Some((kind.format, kind.machine, hash(bytes)));
                }
            }
        }
        files.push(file_row(name, data));
    }
    let (kind, machine, sha256) = main.ok_or("Выбранного EXE или MSI нет в папке.")?;
    // The *approval* still covers the exact name, path and complete tree.
    // The data key is stable across a rename of just the selected binary.
    let neighbours: Vec<_> = files.iter().filter(|v| v["path"] != entry).collect();
    let identity = hash(&serde_json::to_vec(&json!([sha256, neighbours]))?);
    Ok(Review {
        kind,
        machine,
        sha256,
        files,
        identity,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use msi::{Column, Insert, Package, PackageType};
    use std::io::Write;

    fn installer(extra: Option<&str>, all: bool, size: i32, truncated: bool) -> Result<Vec<u8>> {
        let mut pkg = Package::create(PackageType::Installer, Cursor::new(Vec::new()))?;
        pkg.summary_info_mut().set_arch("Intel");
        let key = |s| Column::build(s).primary_key().string(64);
        pkg.create_table(
            "Property",
            vec![key("Property"), Column::build("Value").string(64)],
        )?;
        if all {
            pkg.insert_rows(Insert::into("Property").row(vec!["ALLUSERS".into(), "1".into()]))?;
        }
        pkg.create_table(
            "File",
            vec![
                key("File"),
                Column::build("FileName").string(64),
                Column::build("FileSize").int32(),
            ],
        )?;
        pkg.insert_rows(Insert::into("File").row(vec![
            "test".into(),
            "data.txt".into(),
            size.into(),
        ]))?;
        pkg.create_table("Media", vec![key("Cabinet")])?;
        pkg.insert_rows(Insert::into("Media").row(vec!["#files".into()]))?;
        if let Some(table) = extra {
            pkg.create_table(table, vec![key("ID")])?;
            pkg.insert_rows(Insert::into(table).row(vec!["example".into()]))?;
        }
        let mut builder = cab::CabinetBuilder::new();
        builder
            .add_folder(cab::CompressionType::MsZip)
            .add_file("test");
        let mut cabinet = builder.build(Cursor::new(Vec::new()))?;
        cabinet.next_file()?.unwrap().write_all(b"x")?;
        let mut data = cabinet.finish()?.into_inner();
        if truncated {
            data.pop();
        }
        pkg.write_stream("files")?.write_all(&data)?;
        Ok(pkg.into_inner()?.into_inner())
    }

    #[test]
    fn msi_preflight_rejects_services_global_actions_and_wrong_sizes() -> Result<()> {
        let normal = installer(None, false, 1, false)?;
        assert_eq!(formats::identify(&normal).format, "msi");
        check_msi(&normal)?;
        for table in [
            "ServiceInstall",
            "ServiceControl",
            "CustomAction",
            "MsiDriverPackages",
        ] {
            assert!(check_msi(&installer(Some(table), false, 1, false)?).is_err());
        }
        assert!(check_msi(&installer(None, true, 1, false)?).is_err());
        assert!(check_msi(&installer(None, false, -1, false)?).is_err());
        assert!(check_msi(&installer(None, false, 2, false)?).is_err());
        assert!(check_msi(&installer(None, false, MAX as i32 + 1, false)?).is_err());
        assert!(check_msi(&installer(None, false, 1, true)?).is_err());
        Ok(())
    }
    #[test]
    fn privileged_manifest_markers_and_service_files_are_not_silently_approved() {
        for marker in [
            "requireAdministrator",
            "HighestAvailable",
            "uiAccess=\"true\"",
            "uiAccess  =  'true'",
        ] {
            assert!(has_elevation(marker.as_bytes()));
            assert!(has_elevation(
                &marker
                    .encode_utf16()
                    .flat_map(u16::to_le_bytes)
                    .collect::<Vec<_>>()
            ));
        }
        assert!(!has_elevation(b"asInvoker"));
        assert!(review_program(b"CreateServiceW\0").is_err());
        assert!(review_program(b"ChangeServiceConfigA\0").is_err());
        assert!(host_link("driver.SYS"));
        assert!(host_link("stub.desktop"));
        assert!(!host_link("document.txt"));
        assert!(check_msi(b"not an installer").is_err());
    }
}
