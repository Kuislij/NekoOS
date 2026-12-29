//! User-confirmed folder sessions on the disposable, offline games image only.
//! The reviewed games are used by the tests. This controller has no game IDs,
//! fixture hashes, installer names or per-engine rules.
use crate::game_tree::{CAP, Tree, title};
use crate::{packages, runtime, store::*};
use serde_json::{Value, json};
use std::fs::{self, File};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

const BASE: &str = ".local/share/nekoos/qa-games";
const APPS: &str = ".local/share/applications";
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
        "Изменён ярлык или запись об игре. Чужие файлы не заменены.",
    )
}

fn record(title_str: &str, tree: &Tree, exe: &str) -> Value {
    json!({"schema":1,"id":key(title_str),"name":title_str,"exe":exe,"tree":tree.digest(),"identity":tree.identity})
}

fn menu(name: &str) -> String {
    let id = key(name);
    format!(
        "[Desktop Entry]\nType=Application\nName={name}\nIcon=applications-games\nExec=/usr/local/bin/neko-windows-open --game {id}\nTerminal=false\nCategories=Game;\n"
    )
}

struct Library {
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
            "Папка игры, сохранение или действие изменилось. Откройте файл заново.",
        )?;
        ensure(
            self.summary["enough"] == true,
            "Недостаточно места для отдельной копии и среды Windows.",
        )
    }
}

impl Library {
    fn new(home: PathBuf) -> Result<Self> {
        ensure(
            home.is_absolute()
                && home.canonicalize()?.as_os_str() == home.as_os_str()
                && home.metadata()?.uid() == uid(),
            "Нужен собственный домашний каталог.",
        )?;
        let base = home.join(BASE);
        let stage = base.join("stage");
        let lib = Self { home, base, stage };
        lib.check(false)?;
        Ok(lib)
    }

    fn check(&self, create: bool) -> Result<()> {
        let dev = self.home.metadata()?.dev();
        for path in [
            self.base.join("profiles"),
            self.base.join("library"),
            self.home.join(APPS),
            self.home.join("Games"),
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
        Ok(self.home.join("Games").join(name))
    }
    fn files(&self, name: &str) -> [PathBuf; 2] {
        let id = key(name);
        [
            self.base.join("library").join(format!("{id}.json")),
            self.home.join(APPS).join(format!("neko-game-{id}.desktop")),
        ]
    }
    fn metadata(&self, entry: &Value) -> Result<[(PathBuf, Vec<u8>); 2]> {
        let name = field(entry, "name")?;
        self.location(name)?;
        let [manifest, desktop] = self.files(name);
        Ok([
            (manifest, serde_json::to_vec(entry)?),
            (desktop, menu(name).into_bytes()),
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
        let source = file.parent().ok_or("Укажите папку с игрой.")?;
        let exe = file
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or("Укажите EXE.")?;
        let downloads = self.home.join("Downloads");
        let portable = source.starts_with(&downloads) && source != downloads;
        let installed = source.parent() == Some(self.home.join("Games").as_path());
        ensure(
            (portable || installed) && source.join(exe).as_os_str() == file.as_os_str(),
            "Выберите отдельную папку игры внутри Downloads или установленную игру в Games.",
        )?;
        let content = Tree::from(&self.home, source)?;
        let (machine, sha256) = content.executable(exe)?;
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
        let mut profile = digest(&json!(["progress-1", installed, label, tree, exe]));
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
            packages::RESERVE + content.size + progress.size + CAP * 2
        };
        let available = free(&self.home)?;
        let mut summary = json!({
            "schema":1,"action":action,"file":file,"source":source,"destination":destination,
            "name":name,"target":target,"installed":installed,"exe":exe,"machine":machine,
            "sha256":sha256,"tree":tree,"folder_id":content.identity,"bytes":content.size,
            "entries":content.count(),"profile":profile,"save":progress.digest(),
            "saved_bytes":progress.size,"identity":progress.identity,
            "required":required,"runtime":packages::RUNTIME
        });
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
        let phase = if installing { "installer" } else { "game" };
        let rc = packages::supervise(&self.home, guard, phase, exe, "1")?;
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
            let after = plan.content.changes(Tree::from(&self.home, &work)?)?;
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
                json!({"result":"played","win32":0,"profile":profile,"save":digest,"bytes":after.size}),
            )
        }
    }

    fn apply(&self, action: &str, file: &Path, target: &str, token: &str) -> Result<Value> {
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

pub fn dispatch(args: &[String]) -> Result<u8> {
    // SAFETY: getuid only reads the process identity.
    ensure(
        uid() != 0 && uid() == unsafe { libc::getuid() },
        "Нужен обычный пользователь.",
    )?;
    ensure(
        read(&trusted("games-enabled")?, 64)? == MARKER,
        "Раздел игр доступен только на тестовом диске.",
    )?;
    let lib = Library::new(std::env::var_os("HOME").ok_or("Не задан HOME.")?.into())?;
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
        _ => return Err("Проверьте параметры команды play.".into()),
    };
    if matches!(result["action"].as_str(), Some("install" | "launch")) {
        ensure(
            runtime::available(packages::RUNTIME),
            "Нужная сборка Wine недоступна на тестовом диске.",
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
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let name = format!(
                "neko-game-{}-{}",
                std::process::id(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            );
            let home = std::env::temp_dir().canonicalize().unwrap().join(name);
            DirBuilder::new().mode(0o700).create(&home).unwrap();
            let lib = Library::new(home).unwrap();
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
        fs::write(&desktop, menu(name))?;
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
