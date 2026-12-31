//! User-confirmed sessions on disposable offline images only.
//! The reviewed games are used by the tests. This controller has no game IDs,
//! fixture hashes, installer names or per-engine rules.
use crate::game_tree::{CAP, Tree, title};
use crate::{local, runtime, store::*};
use serde_json::{Value, json};
use std::fs::{self, File};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

const BASE: &str = ".local/share/nekoos/qa-games";
const APPS: &str = ".local/share/applications";
#[cfg(not(feature = "desktop"))]
const MARKER: &[u8] = b"NekoOS offline game test 1\n";

fn valid_id(id: &str) -> bool {
    id.len() == 64
        && id
            .bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

fn digest(value: &Value) -> String {
    hash(value.to_string().as_bytes())
}

fn key(name: &str) -> String {
    digest(&json!(["install", name]))
}

fn field<'a>(data: &'a Value, name: &str) -> Result<&'a str> {
    data[name]
        .as_str()
        .ok_or_else(|| "Неполная запись об установке.".into())
}

fn same_file(file: &Path, content: &[u8]) -> Result<()> {
    let m = file.symlink_metadata()?;
    ensure(
        m.is_file() && m.uid() == uid() && m.nlink() == 1 && read(file, 16384)? == content,
        "Изменён ярлык или запись о программе. Чужие файлы не заменены.",
    )
}

fn record(title_str: &str, tree: &Tree, exe: &str) -> Value {
    json!({"schema":1,"id":key(title_str),"name":title_str,"exe":exe,"tree":tree.digest(),"identity":tree.identity})
}

fn menu(name: &str, local: bool) -> String {
    let id = key(name);
    if local {
        return format!(
            "[Desktop Entry]\nType=Application\nName={name}\nIcon=application-x-executable\nExec=/usr/local/bin/neko-windows-open --local {id}\nTerminal=false\nCategories=Utility;\n"
        );
    }
    format!(
        "[Desktop Entry]\nType=Application\nName={name}\nIcon=applications-games\nExec=/usr/local/bin/neko-windows-open --game {id}\nTerminal=false\nCategories=Game;\n"
    )
}

struct Library {
    local: bool,
    home: PathBuf,
    base: PathBuf,
    stage: PathBuf,
}

struct Plan {
    summary: Value,
    content: Tree,
    progress: Tree,
}

impl Plan {
    fn approve(&self, token: &str) -> Result<()> {
        ensure(
            self.summary["confirmation"] == token && valid_id(token),
            "Файл, папка, сохранение или действие изменилось. Откройте файл заново.",
        )?;
        ensure(
            self.summary["format"] != "msi" || self.summary["action"] == "install",
            "Для MSI выберите установку в отдельную папку.",
        )?;
        ensure(
            self.summary["enough"] == true,
            "Недостаточно места для отдельной копии и среды Windows.",
        )
    }
}

impl Library {
    fn new(home: PathBuf, local: bool) -> Result<Self> {
        ensure(
            home.is_absolute()
                && home.canonicalize()?.as_os_str() == home.as_os_str()
                && home.metadata()?.uid() == uid(),
            "Нужен собственный домашний каталог.",
        )?;
        let base = home.join(if local { local::BASE } else { BASE });
        let stage = base.join("stage");
        let lib = Self {
            home,
            base,
            stage,
            local,
        };
        lib.check(false)?;
        Ok(lib)
    }

    fn folder(&self) -> PathBuf {
        self.home
            .join(if self.local { local::FOLDER } else { "Games" })
    }

    fn check(&self, create: bool) -> Result<()> {
        let dev = self.home.metadata()?.dev();
        for path in [
            self.base.join("profiles"),
            self.base.join("library"),
            self.home.join(APPS),
            self.folder(),
        ] {
            let mut here = self.home.clone();
            for component in path.strip_prefix(&self.home)? {
                here.push(component);
                if !create && !exists(&here)? {
                    break;
                }
                directory(&here)?;
                let m = here.metadata()?;
                ensure(
                    m.dev() == dev && (here != self.base || m.mode() & 0o077 == 0),
                    "Нужна личная папка на домашнем диске.",
                )?;
            }
        }
        Ok(())
    }

    fn location(&self, name: &str) -> Result<PathBuf> {
        ensure(
            title(name),
            "Нужно имя папки до 48 знаков. Подойдут буквы, цифры, пробелы, точка, дефис, скобки и подчёркивание.",
        )?;
        Ok(self.folder().join(name))
    }
    fn files(&self, name: &str) -> [PathBuf; 2] {
        let id = key(name);
        let kind = if self.local { "local" } else { "game" };
        [
            self.base.join("library").join(format!("{id}.json")),
            self.home
                .join(APPS)
                .join(format!("neko-{kind}-{id}.desktop")),
        ]
    }
    fn metadata(&self, entry: &Value) -> Result<[(PathBuf, Vec<u8>); 2]> {
        let name = field(entry, "name")?;
        self.location(name)?;
        let [manifest, desktop] = self.files(name);
        Ok([
            (manifest, serde_json::to_vec(entry)?),
            (desktop, menu(name, self.local).into_bytes()),
        ])
    }
    fn from_menu(&self, id: &str) -> Result<PathBuf> {
        ensure(valid_id(id), "Неверный ярлык.")?;
        let row: Value = serde_json::from_slice(&read(
            &self.base.join("library").join(format!("{id}.json")),
            16384,
        )?)?;
        let name = field(&row, "name")?;
        let exe = field(&row, "exe")?;
        ensure(
            key(name) == id
                && row["id"] == id
                && Path::new(exe).file_name().and_then(|v| v.to_str()) == Some(exe),
            "Повреждён ярлык.",
        )?;
        Ok(self.location(name)?.join(exe))
    }

    fn pending(&self) -> PathBuf {
        self.base.join("pending.json")
    }

    fn plan(&self, action: &str, file: &Path, target: &str) -> Result<Plan> {
        ensure(
            !exists(&self.pending())?,
            "Завершите ранее подтверждённую операцию.",
        )?;
        let source = file.parent().ok_or("Укажите папку с программой.")?;
        let exe = file
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or("Укажите файл программы.")?;
        let downloads = self.home.join("Downloads");
        let single = self.local && source == downloads;
        let portable = source.starts_with(&downloads) && (single || source != downloads);
        let installed = source.parent() == Some(self.folder().as_path());
        ensure(
            (portable || installed) && source.join(exe).as_os_str() == file.as_os_str(),
            if self.local {
                "Выберите программу в Downloads или установленную в Windows Apps."
            } else {
                "Выберите отдельную папку игры внутри Downloads или установленную игру в Games."
            },
        )?;
        let content = if self.local && portable && action == "launch" {
            Tree::selected(&self.home, file)?
        } else if single {
            Tree::single(&self.home, file)?
        } else {
            Tree::from(&self.home, source)?
        };
        let review = self
            .local
            .then(|| local::inspect(&content, exe))
            .transpose()?;
        let (machine, sha256) = match &review {
            Some(r) => (r.machine, r.sha256.clone()),
            None => content.executable(exe)?,
        };
        let name = source
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or("Неверное имя папки.")?;
        let tree = content.digest();
        let label = if installed {
            self.location(name)?;
            let info = record(name, &content, exe);
            for (p, bytes) in self.metadata(&info)? {
                same_file(&p, &bytes)?;
            }
            key(name)
        } else {
            content.identity.clone()
        };
        let mut profile = match &review {
            Some(r) => digest(&json!(["local-1", installed, label, r.identity])),
            None => digest(&json!(["progress-1", installed, label, tree, exe])),
        };
        let mut destination = source.to_owned();
        let mut progress = Tree::default();
        match action {
            "launch" | "remove" if target.is_empty() && (action != "remove" || installed) => {
                let saved = self.base.join("profiles").join(&profile);
                if exists(&saved)? {
                    progress = Tree::from(&self.home, &saved)?;
                    content.fits(&progress)?;
                }
            }
            "install" if portable => {
                destination = self.location(target)?;
                content.writable_target()?;
                for p in self.files(target).iter().chain([&destination]) {
                    ensure(
                        !exists(p)?,
                        "Имя занято. Выберите новое имя, существующая папка и ярлык останутся на месте.",
                    )?;
                }
                profile.clear();
            }
            _ => return Err("Действие недоступно для выбранной программы.".into()),
        }
        let required = if action == "remove" {
            0
        } else {
            local::RESERVE + content.size + progress.size + CAP * 2
        };
        let available = free(&self.home)?;
        let mut summary = json!({
            "schema":1,"action":action,"file":file,"source":source,"destination":destination,
            "name":name,"target":target,"installed":installed,"exe":exe,"machine":machine,
            "sha256":sha256,"tree":tree,"folder_id":content.identity,"bytes":content.size,
            "entries":content.count(),"profile":profile,"save":progress.digest(),
            "saved_bytes":progress.size,"identity":progress.identity,
            "required":required,"runtime":local::RUNTIME
        });
        if let Some(review) = review {
            summary["unverified"] = json!(true);
            summary["origin"] = json!("local");
            summary["scope"] = json!(if single { "selection" } else { "folder" });
            summary["format"] = json!(review.kind);
            summary["files"] = Value::Array(review.files);
            summary["saved_files"] = Value::Array(local::saved(&progress)?);
            summary["permissions"] = match action {
                "install" => json!(["input-copy", "install-output", "private-window"]),
                "launch" => json!(["input-copy", "private-data", "private-window"]),
                _ => json!([]),
            };
            summary["denied"] = json!([
                "host-home",
                "host-displays",
                "host-devices",
                "host-clipboard",
                "network",
                "host-admin"
            ]);
        }
        // Available bytes legitimately vary. Re-check the threshold, never
        // approve a changed file, operation, working directory or save.
        summary["confirmation"] = json!(digest(&summary));
        summary["free"] = json!(available);
        summary["enough"] = json!(available >= required);
        Ok(Plan {
            summary,
            content,
            progress,
        })
    }

    fn clean(&self) -> Result<()> {
        ensure(
            !exists(&self.pending())?,
            "Не завершена предыдущая установка.",
        )?;
        if exists(&self.stage)? {
            directory(&self.stage)?;
            ensure(
                self.stage.metadata()?.dev() == self.home.metadata()?.dev(),
                "Изменился диск временного каталога.",
            )?;
            fs::remove_dir_all(&self.stage)?;
            sync(&self.base)?;
        }
        Ok(())
    }

    fn journal(&self, action: &str, entry: Value) -> Result<()> {
        let pending = json!({"action":action,"entry":entry});
        let temp = self.stage.join("intent");
        create(&temp, &serde_json::to_vec(&pending)?)?;
        move_new(&temp, &self.pending())
    }

    // Only an already approved, finished installation or removal has an
    // intent. Recovery never re-executes Windows code or adopts a different tree.
    fn finish(&self) -> Result<Value> {
        let pending = self.pending();
        let data: Value = serde_json::from_slice(&read(&pending, 16384)?)?;
        let entry = &data["entry"];
        let name = field(entry, "name")?;
        let target = self.location(name)?;
        let remove = field(&data, "action")? == "remove";
        ensure(
            remove || data["action"] == "install",
            "Неверное действие в журнале.",
        )?;
        directory(&self.stage)?;
        let folder = self.stage.join("release");
        let (from, to) = if remove {
            (&target, &folder)
        } else {
            (&folder, &target)
        };
        let check = |p: &Path| -> Result<()> {
            let tree = Tree::from(&self.home, p)?;
            ensure(
                *entry == record(name, &tree, &tree.main_program()?),
                "Папка игры изменилась. Операция остановлена.",
            )
        };
        let files = self.metadata(entry)?;
        for (path, bytes) in &files {
            if exists(path)? {
                same_file(path, bytes)?;
            }
        }
        if exists(from)? {
            check(from)?;
            move_new(from, to)?;
        }
        check(to)?;
        for (n, (path, bytes)) in files.iter().enumerate() {
            if exists(path)? {
                same_file(path, bytes)?;
                if remove {
                    discard(path)?;
                    sync(path.parent().unwrap())?;
                }
            } else if !remove {
                let tmp = self.stage.join(format!("meta-{n}"));
                discard(&tmp)?;
                create(&tmp, bytes)?;
                move_new(&tmp, path)?;
            }
        }
        check(to)?;
        discard(&pending)?;
        sync(&self.base)?;
        self.clean()?;
        Ok(
            json!({"result":if remove{"removed"}else{"installed"},"entry":entry,
                  "file":target.join(field(entry,"exe")?)}),
        )
    }

    fn execute(&self, plan: &Plan, guard: &File) -> Result<Value> {
        let summary = &plan.summary;
        let action = field(summary, "action")?;
        let exe = field(summary, "exe")?;
        let staging = &self.stage;
        directory(staging)?;
        if action == "remove" {
            self.journal(action, record(field(summary, "name")?, &plan.content, exe))?;
            return self.finish();
        }
        let work = staging.join("work");
        directory(&work)?;
        plan.content.write(&work)?;
        let installing = action == "install";
        let output = work.join("Install");
        if installing {
            directory(&output)?;
        } else {
            plan.progress.write(&work)?;
        }
        let phase = match (self.local, installing) {
            (true, true) if summary["format"] == "msi" => "local-msi",
            (true, true) => "local-setup",
            (true, false) => "local-app",
            (false, true) => "installer",
            (false, false) => "game",
        };
        let rc = local::supervise(&self.home, guard, phase, exe, "1")?;
        match rc {
            0 => (),
            1223 if installing => return Ok(json!({"result":"cancelled","win32":rc})),
            2 if installing => {
                return Err(
                    "Установщик не нашёл часть данных. Проверьте соседние файлы и повторите."
                        .into(),
                );
            }
            112 => return Err("Недостаточно места. Освободите место и повторите.".into()),
            740 if self.local => {
                return Err("Программа запросила повышение прав. Запуск остановлен.".into());
            }
            _ => {
                return Err(format!(
                    "Программа завершилась с кодом Windows {rc}. Изменения не применены."
                )
                .into());
            }
        }
        // External changes during an interactive wizard cannot redirect a
        // commit or overwrite a save that changed while the game was running.
        self.plan(
            action,
            Path::new(field(summary, "file")?),
            field(summary, "target")?,
        )?
        .approve(field(summary, "confirmation")?)?;
        if installing {
            let result = Tree::from(&self.home, &output)?;
            let main = result.main_program()?;
            if self.local {
                local::inspect(&result, &main)?;
            }
            let release = staging.join("release");
            directory(&release)?;
            result.write(&release)?;
            let verified = Tree::from(&self.home, &release)?;
            ensure(
                result.digest() == verified.digest(),
                "Состав установленной папки изменился.",
            )?;
            self.journal(action, record(field(summary, "target")?, &verified, &main))?;
            self.finish()
        } else {
            let current = if self.local && summary["installed"] == false {
                Tree::selected(&self.home, &work.join(exe))?
            } else {
                Tree::from(&self.home, &work)?
            };
            let after = plan.content.changes(current)?;
            if self.local {
                local::saved(&after)?;
            }
            let digest = after.digest();
            let profile = field(summary, "profile")?;
            if digest != summary["save"] {
                let next = staging.join("next");
                directory(&next)?;
                after.write(&next)?;
                let saved = self.base.join("profiles").join(profile);
                publish(&next, &saved)?;
            }
            Ok(
                json!({"result":if self.local {"opened"} else {"played"},"win32":0,"profile":profile,"save":digest,"bytes":after.size}),
            )
        }
    }

    fn apply(&self, action: &str, file: &Path, target: &str, token: &str) -> Result<Value> {
        if self.local && action != "remove" {
            local::require_isolation()?;
        }
        self.check(true)?;
        let guard = acquire(&self.base)?;
        let plan = self.plan(action, file, target)?;
        plan.approve(token)?;
        self.clean()?;
        let result = self.execute(&plan, &guard);
        if !exists(&self.pending())? {
            self.clean()?;
        }
        result
    }
}

pub fn dispatch(args: &[String], local: bool) -> Result<u8> {
    // SAFETY: getuid only reads the process identity.
    ensure(
        uid() != 0 && uid() == unsafe { libc::getuid() },
        "Нужен обычный пользователь.",
    )?;
    if local {
        ensure(
            read(&local::trusted("local-enabled")?, 64)? == local::MARKER,
            "Компонент Windows выключен или повреждён.",
        )?;
    } else {
        #[cfg(feature = "desktop")]
        return Err("Неизвестный режим открытия программы.".into());
        #[cfg(not(feature = "desktop"))]
        ensure(
            read(&trusted("games-enabled")?, 64)? == MARKER,
            "Раздел игр доступен только на тестовом диске.",
        )?;
    }
    let lib = Library::new(
        std::env::var_os("HOME").ok_or("Не задан HOME.")?.into(),
        local,
    )?;
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    let result = match words.as_slice() {
        ["plan", action, target, "--", file] => lib.plan(action, Path::new(file), target)?.summary,
        ["menu", id] => lib.plan("launch", &lib.from_menu(id)?, "")?.summary,
        ["apply", action, target, "--accept", token, "--", file] => {
            lib.apply(action, Path::new(file), target, token)?
        }
        ["recover"] => {
            lib.check(true)?;
            let _guard = acquire(&lib.base)?;
            lib.finish()?
        }
        _ => return Err("Проверьте параметры команды запуска.".into()),
    };
    if matches!(result["action"].as_str(), Some("install" | "launch")) {
        if local {
            local::require_isolation()?;
        }
        ensure(
            runtime::available(local::RUNTIME),
            "Нужная сборка Wine недоступна.",
        )?;
    }
    println!("{result}");
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::formats::tests::pe;
    use std::fs::DirBuilder;
    use std::os::unix::fs::{DirBuilderExt, symlink};
    use std::sync::atomic::{AtomicU64, Ordering};

    struct Fixture(Library);
    impl Fixture {
        fn new() -> Self {
            Self::with_mode(false)
        }
        fn with_mode(local: bool) -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let name = format!(
                "neko-game-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            );
            let home = std::env::temp_dir().canonicalize().unwrap().join(name);
            DirBuilder::new().mode(0o700).create(&home).unwrap();
            let lib = Library::new(home, local).unwrap();
            directory(&lib.home.join("Downloads")).unwrap();
            Self(lib)
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            fs::remove_dir_all(&self.0.home).unwrap();
        }
    }
    fn sample(folder: &Path) -> Result<PathBuf> {
        directory(folder)?;
        directory(&folder.join("Файлы"))?;
        create(&folder.join("Файлы/a  b.txt"), b"map")?;
        let file = folder.join("Run  me.exe");
        create(&file, &pe())?;
        Ok(file)
    }

    fn resize(path: &Path, len: u64) -> Result<()> {
        File::options().write(true).open(path)?.set_len(len)?;
        Ok(())
    }

    #[test]
    fn portable_pe_budget_binds_the_entire_file_in_both_copies() -> Result<()> {
        use std::os::unix::fs::FileExt;
        let Fixture(ref l) = Fixture::with_mode(true);
        let dir = l.home.join("Downloads/Пример");
        let file = sample(&dir)?;
        resize(&file, MAX + 1)?;
        let plan = l.plan("launch", &file, "")?;
        assert_eq!(plan.summary["bytes"], MAX + 4);
        assert!(l.plan("install", &file, "Test").is_err());
        assert!(
            Library::new(l.home.clone(), false)?
                .plan("launch", &file, "")
                .is_err()
        );
        let copy = l.home.join("work");
        directory(&copy)?;
        plan.content.write(&copy)?;
        let work = copy.join(file.file_name().unwrap());
        create(&copy.join("save.dat"), b"new")?;
        let after = plan.content.changes(Tree::selected(&l.home, &work)?)?;
        assert_eq!(after.size, 3);
        assert_eq!(local::saved(&after)?.len(), 1);
        for path in [&work, &file] {
            File::options()
                .write(true)
                .open(path)?
                .write_all_at(b"x", MAX)?;
        }
        assert!(
            plan.content
                .changes(Tree::selected(&l.home, &work)?)
                .is_err()
        );
        let token = field(&plan.summary, "confirmation")?;
        assert!(l.plan("launch", &file, "")?.approve(token).is_err());
        File::options()
            .write(true)
            .open(&file)?
            .write_all_at(b"requireAdministrator", MAX - 19)?;
        assert!(l.plan("launch", &file, "").is_err());
        assert!(!l.base.exists());
        Ok(())
    }

    #[test]
    fn portable_budget_excludes_neighbours_saves_and_other_formats() -> Result<()> {
        let Fixture(ref l) = Fixture::with_mode(true);
        let dir = l.home.join("Downloads/One");
        let file = sample(&dir)?;
        let other = dir.join("Two.exe");
        create(&other, &pe())?;
        resize(&other, MAX + 1)?;
        assert!(Tree::selected(&l.home, &file).is_err());
        assert!(Tree::from(&l.home, &dir).is_err());
        let nested = dir.join("Файлы").join(file.file_name().unwrap());
        fs::rename(&other, &nested)?;
        assert!(Tree::selected(&l.home, &file).is_err());
        let single = l.home.join("Downloads/Example.EXE");
        fs::rename(&nested, &single)?;
        assert_eq!(l.plan("launch", &single, "")?.summary["entries"], 1);
        assert!(l.plan("install", &single, "Example").is_err());
        let msi = single.with_extension("msi");
        fs::rename(&single, &msi)?;
        assert!(Tree::selected(&l.home, &msi).is_err());
        fs::rename(&msi, &single)?;
        fs::write(&single, b"MZ")?;
        resize(&single, MAX + 1)?;
        assert!(Tree::selected(&l.home, &single).is_err());
        Ok(())
    }

    #[test]
    fn portable_budget_cannot_expand_the_folder() -> Result<()> {
        let Fixture(ref l) = Fixture::with_mode(true);
        let dir = l.home.join("Downloads/Sample");
        let file = sample(&dir)?;
        resize(&file, CAP / 2 + 1)?;
        assert!(Tree::selected(&l.home, &file).is_err());
        resize(&file, CAP / 2)?;
        let a = dir.join("a.dat");
        let b = dir.join("b.dat");
        create(&a, b"")?;
        create(&b, b"")?;
        resize(&a, MAX)?;
        resize(&b, MAX - 3)?;
        assert_eq!(Tree::selected(&l.home, &file)?.size, CAP);
        resize(&b, MAX - 2)?;
        assert!(Tree::selected(&l.home, &file).is_err());
        Ok(())
    }

    #[test]
    fn local_review_copies_one_download_and_no_siblings() -> Result<()> {
        let Fixture(ref l) = Fixture::with_mode(true);
        let downloads = l.home.join("Downloads");
        let file = downloads.join("Мой файл.EXE");
        create(&file, &pe())?;
        create(&downloads.join("private.txt"), b"secret")?;
        let view = l.plan("launch", &file, "")?;
        let doc = &view.summary;
        assert_eq!(doc["format"], "pe-gui");
        assert_eq!(doc["scope"], "selection");
        assert_eq!(doc["unverified"], true);
        assert_eq!(doc["files"].as_array().unwrap().len(), 1);
        assert_eq!(doc["files"][0]["path"], "Мой файл.EXE");
        assert!(!doc.to_string().contains("private.txt"));
        assert!(doc["saved_files"].as_array().unwrap().is_empty());
        assert!(!l.base.exists() && !l.folder().exists());
        let renamed = downloads.join("-two.exe");
        fs::rename(&file, &renamed)?;
        let next = l.plan("launch", &renamed, "")?;
        assert_eq!(doc["profile"], next.summary["profile"]);
        assert!(next.approve(field(doc, "confirmation")?).is_err());
        let stale = field(&next.summary, "confirmation")?;
        let mut other = pe();
        other.push(1);
        fs::write(&renamed, &other)?;
        let replacement = l.plan("launch", &renamed, "")?;
        assert!(replacement.approve(stale).is_err());
        assert_ne!(replacement.summary["profile"], doc["profile"]);
        symlink(&renamed, &file)?;
        assert!(l.plan("launch", &file, "").is_err());
        fs::remove_file(&file)?;
        fs::hard_link(&renamed, &file)?;
        assert!(l.plan("launch", &file, "").is_err());
        assert!(!l.base.exists());
        Ok(())
    }

    #[cfg(feature = "desktop")]
    #[test]
    fn original_cannot_supply_the_private_documents_area() -> Result<()> {
        let Fixture(ref l) = Fixture::with_mode(true);
        let dir = l.home.join("Downloads/Пример");
        let file = sample(&dir)?;
        let _ = l.plan("launch", &file, "")?;
        for name in [".neko-private-v1", ".Neko-Private-v1"] {
            let path = dir.join(name);
            directory(&path)?;
            assert!(l.plan("launch", &file, "").is_err());
            fs::remove_dir(path)?;
        }
        let _ = l.plan("launch", &file, "")?;
        Ok(())
    }

    #[test]
    fn local_folder_review_binds_all_files_action_and_profile() -> Result<()> {
        let Fixture(ref l) = Fixture::with_mode(true);
        let dir = l.home.join("Downloads/Пример");
        let file = sample(&dir)?;
        let twin = sample(&l.home.join("Downloads/Копия"))?;
        let view = l.plan("launch", &file, "")?;
        let token = field(&view.summary, "confirmation")?;
        assert_eq!(view.summary["scope"], "folder");
        assert_eq!(view.summary["entries"], 3);
        assert_ne!(
            view.summary["profile"],
            l.plan("launch", &twin, "")?.summary["profile"]
        );
        let install = l.plan("install", &file, "Первая")?;
        assert!(install.approve(token).is_err());
        assert_eq!(
            install.summary["destination"],
            json!(l.home.join("Windows Apps/Первая"))
        );
        assert!(!l.base.exists());
        let hidden = dir.join(".добавлен");
        create(&hidden, b"data")?;
        let amended = l.plan("launch", &file, "")?;
        assert!(amended.approve(token).is_err());
        assert!(
            amended.summary["files"]
                .as_array()
                .unwrap()
                .iter()
                .any(|r| r["path"] == ".добавлен")
        );
        fs::remove_file(hidden)?;
        let renamed = dir.join("Тест.exe");
        fs::rename(&file, &renamed)?;
        let plan = l.plan("launch", &renamed, "")?;
        assert_eq!(view.summary["profile"], plan.summary["profile"]);
        assert!(plan.approve(token).is_err());
        l.check(true)?;
        let storage = l
            .base
            .join("profiles")
            .join(field(&plan.summary, "profile")?);
        directory(&storage)?;
        create(&storage.join("итог.txt"), b"1")?;
        let resumed = l.plan("launch", &renamed, "")?;
        assert!(
            resumed
                .approve(field(&plan.summary, "confirmation")?)
                .is_err()
        );
        assert_eq!(resumed.summary["saved_files"][0]["path"], "итог.txt");
        create(&storage.join("nested.dat"), &pe())?;
        assert!(l.plan("launch", &renamed, "").is_err());
        Ok(())
    }

    #[test]
    fn local_inert_rejections_and_separate_desktop_entry() -> Result<()> {
        let Fixture(ref l) = Fixture::with_mode(true);
        let folder = l.home.join("Downloads/Install");
        let file = sample(&folder)?;
        for (name, content) in [
            ("broken.msi", b"bad".as_slice()),
            ("service.sys", b"driver"),
            (
                "hidden.exe.manifest",
                b"<requestedExecutionLevel level='requireAdministrator'>",
            ),
            ("link.desktop", b"[Desktop Entry]"),
        ] {
            create(&folder.join(name), content)?;
            assert!(l.plan("install", &file, "Test").is_err());
            fs::remove_file(folder.join(name))?;
        }
        assert!(!l.base.exists());
        assert_eq!(l.folder(), l.home.join(local::FOLDER));
        let name = "Test";
        assert!(menu(name, true).contains(&format!("--local {}", key(name))));
        assert_ne!(menu(name, true), menu(name, false));
        assert!(
            l.files(name)[1]
                .file_name()
                .unwrap()
                .to_str()
                .unwrap()
                .starts_with("neko-local-")
        );
        assert!(
            l.plan("launch", &l.home.join("Games/Other/Test.exe"), "")
                .is_err()
        );
        assert!(
            Library::new(l.home.clone(), false)?
                .plan("launch", &file, "")?
                .approve(field(
                    &l.plan("launch", &file, "")?.summary,
                    "confirmation"
                )?)
                .is_err()
        );
        Ok(())
    }
    #[test]
    fn inspect_does_not_create_profiles_and_approval_binds_to_resources_and_intent() -> Result<()> {
        let Fixture(ref l) = Fixture::new();
        let file = sample(&l.home.join("Downloads/Новая  игра"))?;
        let view = l.plan("launch", &file, "")?;
        let token = field(&view.summary, "confirmation")?;
        let plan = l.plan("install", &file, "Игра  тест")?;
        let install = field(&plan.summary, "confirmation")?;
        assert!(plan.approve(token).is_err());
        assert!(
            l.plan("install", &file, "Другое")?
                .approve(install)
                .is_err()
        );
        assert!(!l.base.exists());
        fs::write(file.parent().unwrap().join("Файлы/a  b.txt"), b"new")?;
        assert!(l.plan("launch", &file, "")?.approve(token).is_err());
        assert!(
            l.plan("install", &file, "Игра  тест")?
                .approve(install)
                .is_err()
        );
        assert!(!l.home.join("Games").exists());
        Ok(())
    }
    #[test]
    fn same_bytes_in_two_folders_remain_distinct_after_rename() -> Result<()> {
        let Fixture(ref l) = Fixture::new();
        let first = l.home.join("Downloads/Весна");
        let second = l.home.join("Downloads/Зима");
        let moved = l.home.join("Downloads/В пути");
        let a = sample(&first)?;
        let b = sample(&second)?;
        let va = l.plan("launch", &a, "")?;
        let vb = l.plan("launch", &b, "")?;
        assert_eq!(va.summary["tree"], vb.summary["tree"]);
        assert_ne!(va.summary["profile"], vb.summary["profile"]);
        fs::rename(first, &moved)?;
        let after = l.plan("launch", &moved.join(a.file_name().unwrap()), "")?;
        assert_eq!(va.summary["profile"], after.summary["profile"]);
        assert_ne!(va.summary["confirmation"], after.summary["confirmation"]);
        Ok(())
    }
    #[test]
    fn no_links_or_windows_aliases_and_only_new_files_survive() -> Result<()> {
        let Fixture(ref l) = Fixture::new();
        let src = l.home.join("Downloads/Source");
        let outside = l.home.join("Other");
        create(&outside, b"secret")?;
        let file = sample(&src)?;
        let view = l.plan("launch", &file, "")?;
        let copy = l.home.join("проба");
        directory(&copy)?;
        view.content.write(&copy)?;
        let read_back = || Tree::from(&l.home, &copy);
        for name in [
            "NUL.txt",
            "prn",
            "a.",
            "xx:ads",
            "run  ME.EXE",
            "lpt8",
            "a\\b",
            "x\u{202e}y",
        ] {
            let bad = copy.join(name);
            create(&bad, b"x")?;
            assert!(read_back().is_err(), "{name}");
            fs::remove_file(bad)?;
        }
        let link = copy.join("extra");
        symlink(&outside, &link)?;
        assert!(read_back().is_err());
        fs::remove_file(&link)?;
        fs::hard_link(&outside, &link)?;
        assert!(read_back().is_err());
        fs::remove_file(&link)?;
        create(&copy.join("Файлы/progress"), b"save")?;
        let changes = view.content.changes(read_back()?)?;
        assert_eq!(changes.size, 4);
        assert_eq!(changes.count(), 2);
        fs::write(copy.join("Файлы/a  b.txt"), b"other")?;
        assert!(view.content.changes(read_back()?).is_err());
        assert_eq!(fs::read(outside)?, b"secret");
        Ok(())
    }
    #[test]
    fn finish_after_folder_rename_and_remove_keep_progress_and_neighbours() -> Result<()> {
        let Fixture(ref l) = Fixture::new();
        let name = "Моя  игра";
        for bad in [
            "",
            "..",
            "../x",
            "x/y",
            "X\nExec=run",
            "con",
            " a",
            "а%U",
            "x.",
        ] {
            assert!(l.location(bad).is_err(), "{bad}");
        }
        l.check(true)?;
        let guard = acquire(&l.base)?;
        assert!(acquire(&l.base).is_err());
        let next = sample(&l.location("Сосед")?)?;
        directory(&l.stage)?;
        let folder = l.stage.join("release");
        let image = sample(&folder)?;
        let exe = image.file_name().unwrap().to_str().unwrap();
        let tree = Tree::from(&l.home, &folder)?;
        let entry = record(name, &tree, exe);
        l.journal("install", entry.clone())?;
        let dest = l.location(name)?;
        move_new(&folder, &dest)?;
        assert!(l.plan("launch", &next, "").is_err());
        l.finish()?;
        let file = l.from_menu(&key(name))?;
        assert_eq!(file, dest.join(exe));
        let p = l.plan("launch", &file, "")?;
        let saves = l.base.join("profiles").join(field(&p.summary, "profile")?);
        directory(&saves)?;
        create(&saves.join("level"), b"03")?;
        let removal = l.plan("remove", &file, "")?;
        assert!(
            l.plan("launch", &file, "")?
                .approve(field(&p.summary, "confirmation")?)
                .is_err()
        );
        let desktop = l.files(name)[1].clone();
        fs::write(&desktop, b"unrelated")?;
        assert!(l.plan("remove", &file, "").is_err());
        fs::write(&desktop, menu(name, false))?;
        drop(guard);
        l.apply(
            "remove",
            &file,
            "",
            field(&removal.summary, "confirmation")?,
        )?;
        assert!(l.files(name).iter().all(|f| !f.exists()));
        assert!(!dest.exists() && next.exists() && !l.pending().exists());
        assert_eq!(fs::read(saves.join("level"))?, b"03");
        Ok(())
    }
    #[test]
    fn never_replace_a_path_created_after_approval() -> Result<()> {
        let Fixture(ref l) = Fixture::new();
        let dest = l.home.join("Games/Тест");
        let exe = sample(&l.home.join("Downloads/Install"))?;
        let plan = l.plan("install", &exe, "Тест")?;
        l.check(true)?;
        directory(&dest)?;
        create(&dest.join("mine"), b"keep")?;
        assert!(
            l.apply(
                "install",
                &exe,
                "Тест",
                field(&plan.summary, "confirmation")?
            )
            .is_err()
        );
        directory(&l.stage)?;
        assert!(move_new(&l.stage, &dest).is_err());
        assert_eq!(fs::read(dest.join("mine"))?, b"keep");
        Ok(())
    }
}
