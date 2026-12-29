// Relink one verified program after an offline, file-level copy of HOME.
// Never search by executable hash alone: the same release can be in two
// folders with different saves. Never start the executable or import code.
#[allow(dead_code)]
#[path = "../runner/cli.rs"]
mod cli;
#[allow(dead_code)]
#[path = "../runner/formats.rs"]
mod formats;
#[allow(dead_code)]
#[path = "../runner/game_tree.rs"]
mod game_tree;
#[allow(dead_code)]
#[path = "../runner/local.rs"]
mod local;
#[allow(dead_code)]
#[path = "../runner/protocol.rs"]
mod protocol;
#[allow(dead_code)]
#[path = "../runner/runtime.rs"]
mod runtime;
#[allow(dead_code)]
#[path = "../runner/store.rs"]
mod store;

use game_tree::Tree;
use serde_json::{Value, json};
use std::ffi::CString;
use std::fs::{File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Component, Path, PathBuf};
use store::{Result, ensure, exists, hash, read, uid};

const CHANGED: &str = "Состав программы, сохранения или папки изменился. Проверьте копию.";
const UNSAFE: &str = "Нужны личные папки без ссылок на разных дисках.";
const BAD_NAME: &str = "Укажите относительное имя EXE в Downloads или Windows Apps.";

fn key(value: Value) -> String {
    hash(value.to_string().as_bytes())
}

fn directory(path: &Path) -> Result<File> {
    let dir = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
        .open(path)?;
    let meta = dir.metadata()?;
    ensure(
        path.is_absolute()
            && path.canonicalize()?.as_os_str() == path.as_os_str()
            && meta.uid() == uid()
            && meta.mode() & 0o022 == 0,
        UNSAFE,
    )?;
    Ok(dir)
}

fn stamp(file: &File) -> Result<(u64, u64)> {
    let meta = file.metadata()?;
    Ok((meta.dev(), meta.ino()))
}

struct Home {
    path: PathBuf,
    base: PathBuf,
    root: File,
    lock: File,
}

impl Home {
    fn open(path: &Path) -> Result<Self> {
        let root = directory(path)?;
        let base = path.join(local::BASE);
        ensure(
            base.canonicalize()?.as_os_str() == base.as_os_str()
                && base.join("lock").symlink_metadata()?.is_file(),
            UNSAFE,
        )?;
        let lock = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(base.join("lock"))?;
        let home = Self {
            path: path.into(),
            base,
            root,
            lock,
        };
        home.check()?;
        home.lock
            .try_lock()
            .map_err(|_| "Закройте приложения Windows до переноса.")?;
        Ok(home)
    }

    fn folder(&self, path: &Path) -> Result<File> {
        ensure(path.starts_with(&self.path), UNSAFE)?;
        let mut current = directory(&self.path)?;
        ensure(stamp(&current)? == stamp(&self.root)?, CHANGED)?;
        let device = current.metadata()?.dev();
        let mut here = self.path.clone();
        for part in path.strip_prefix(&self.path)?.components() {
            ensure(matches!(part, Component::Normal(_)), UNSAFE)?;
            here.push(part);
            current = directory(&here)?;
            ensure(current.metadata()?.dev() == device, UNSAFE)?;
        }
        Ok(current)
    }

    fn check(&self) -> Result<()> {
        let base = self.folder(&self.base)?;
        ensure(base.metadata()?.mode() & 0o077 == 0, UNSAFE)?;
        let lock = self.base.join("lock").symlink_metadata()?;
        ensure(
            lock.is_file()
                && lock.uid() == uid()
                && lock.nlink() == 1
                && lock.dev() == self.root.metadata()?.dev()
                && lock.mode() & 0o022 == 0
                && (lock.dev(), lock.ino()) == stamp(&self.lock)?,
            UNSAFE,
        )?;
        ensure(
            !exists(&self.base.join("pending.json"))? && !exists(&self.base.join("stage"))?,
            "Завершите прерванную операцию в исходном профиле.",
        )?;
        self.folder(&self.base.join("profiles"))?;
        Ok(())
    }

    fn matches(&self, path: &Path, expected: &[u8]) -> Result<()> {
        self.folder(path.parent().ok_or(UNSAFE)?)?;
        let m = path.symlink_metadata()?;
        ensure(
            m.is_file()
                && m.nlink() == 1
                && m.uid() == uid()
                && m.mode() & 0o022 == 0
                && m.dev() == self.root.metadata()?.dev()
                && read(path, 16384)? == expected,
            CHANGED,
        )
    }

    fn program(&self, relative: &Path) -> Result<Tree> {
        let file = self.path.join(relative);
        let parent = file.parent().ok_or(BAD_NAME)?;
        self.folder(parent)?;
        if parent == self.path.join("Downloads") {
            Tree::single(&self.path, &file)
        } else {
            Tree::from(&self.path, parent)
        }
    }

    fn saved(&self, id: &str, app: &Tree) -> Result<Tree> {
        let save = Tree::from(&self.path, &self.base.join("profiles").join(id))?;
        app.fits(&save)?;
        local::saved(&save)?;
        Ok(save)
    }
}

struct Change {
    folder: PathBuf,
    old: String,
    new: String,
    // Only the installed manifest changes in place. Its old bytes will
    // survive under a separate name. Portable saves move without overwrite.
    replacement: Option<Vec<u8>>,
}

struct Plan {
    summary: Value,
    change: Option<Change>,
}

fn inspect(source: &Home, copy: &Home, relative: &Path) -> Result<Plan> {
    source.check()?;
    copy.check()?;
    ensure(
        source.root.metadata()?.dev() != copy.root.metadata()?.dev()
            && !source.path.starts_with(&copy.path)
            && !copy.path.starts_with(&source.path),
        UNSAFE,
    )?;
    let plain = relative.to_str().ok_or(BAD_NAME)?;
    ensure(
        !plain.chars().any(char::is_control)
            && !relative.is_absolute()
            && plain.split('/').all(|x| !matches!(x, "" | "." | "..")),
        BAD_NAME,
    )?;
    let parent = relative.parent().ok_or(BAD_NAME)?;
    let exe = relative
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or(BAD_NAME)?;
    let installed = parent.parent() == Some(Path::new(local::FOLDER));
    ensure(
        (installed || parent.starts_with("Downloads"))
            && exe.to_ascii_lowercase().ends_with(".exe"),
        BAD_NAME,
    )?;
    let before = source.program(relative)?;
    let after = copy.program(relative)?;
    let digest = before.digest();
    ensure(
        digest == after.digest() && before.identity != after.identity,
        CHANGED,
    )?;
    let review = local::inspect(&before, exe)?;
    ensure(review.kind == "pe-gui", BAD_NAME)?;
    let name = parent
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or(BAD_NAME)?;
    let id = key(json!(["install", name]));
    // This is the local-1 data key in runner/games.rs. The independent
    // desktop check compares both values with the actual packaged planner.
    let profile = |t: &Tree| {
        key(json!([
            "local-1",
            installed,
            if installed { &id } else { &t.identity },
            review.identity
        ]))
    };
    let old = profile(&before);
    let new = profile(&after);
    let profiles = copy.base.join("profiles");
    let originally_saved = exists(&source.base.join("profiles").join(&old))?;
    let (change, completed) = if installed {
        ensure(game_tree::title(name) && new == old, BAD_NAME)?;
        let record = |t: &Tree| {
            json!({"schema":1,"id":id,"name":name,"exe":exe,
            "tree":digest,"identity":t.identity})
            .to_string()
            .into_bytes()
        };
        let previous = record(&before);
        let next = record(&after);
        let desktop = format!(
            "[Desktop Entry]\nType=Application\nName={name}\nIcon=application-x-executable\nExec=/usr/local/bin/neko-windows-open --local {id}\nTerminal=false\nCategories=Utility;\n"
        );
        for home in [source, copy] {
            home.matches(
                &home
                    .path
                    .join(".local/share/applications")
                    .join(format!("neko-local-{id}.desktop")),
                desktop.as_bytes(),
            )?;
        }
        let filename = format!("{id}.json");
        let archive = format!(".transfer-{id}-{}", hash(&previous));
        let folder = copy.base.join("library");
        source.matches(&source.base.join("library").join(&filename), &previous)?;
        copy.folder(&folder)?;
        let saved = folder.join(&archive);
        let path = folder.join(&filename);
        let done = exists(&saved)? && read(&saved, 16384)? == previous;
        copy.matches(&path, if done { &next } else { &previous })?;
        if exists(&saved)? {
            copy.matches(&saved, if done { &previous } else { &next })?;
        }
        (
            Change {
                folder,
                old: filename,
                new: archive,
                replacement: Some(next),
            },
            done,
        )
    } else {
        ensure(
            originally_saved && old != new,
            "Нет исходного сохранения для переносимой программы.",
        )?;
        let done = exists(&profiles.join(&new))?;
        ensure(
            exists(&profiles.join(&old))? != done,
            "Сохранение отсутствует или новая копия уже имеет свой прогресс.",
        )?;
        (
            Change {
                folder: profiles,
                old: old.clone(),
                new: new.clone(),
                replacement: None,
            },
            done,
        )
    };
    let saved = if originally_saved {
        let a = source.saved(&old, &before)?;
        let b = copy.saved(if completed { &new } else { &old }, &after)?;
        ensure(a.digest() == b.digest(), CHANGED)?;
        json!({"sha256":a.digest(), "bytes":a.size,"entries":a.count(),
               "original_id":a.identity,"copy_id":b.identity})
    } else {
        ensure(!exists(&copy.base.join("profiles").join(&new))?, CHANGED)?;
        Value::Null
    };
    let mut summary = json!({
        "schema":1, "state":if completed {"current"} else {"ready"},
        "action":if installed {"installed-record"} else {"portable-save"},
        "source":source.path, "destination":copy.path, "program":plain,
        "source_disk":stamp(&source.root)?, "target_disk":stamp(&copy.root)?,
        "folder":stamp(&copy.folder(&change.folder)?)?,
        "old_identity":before.identity, "new_identity":after.identity,
        "sha256":review.sha256,"tree":digest,"machine":review.machine,
        "old_profile":old, "new_profile":new, "save":saved
    });
    if !completed {
        summary["confirmation"] = json!(key(summary.clone()));
    }
    Ok(Plan {
        summary,
        change: (!completed).then_some(change),
    })
}

// Both names are built from checked hashes. Rename relative to a pinned
// directory, and never unlink any old or unexpectedly substituted object.
fn rename_at(parent: &File, a: &str, b: &str, replace: bool) -> Result<()> {
    let from = CString::new(a)?;
    let to = CString::new(b)?;
    let flags = if replace {
        libc::RENAME_EXCHANGE
    } else {
        libc::RENAME_NOREPLACE
    };
    // SAFETY: both buffers and the directory descriptor are live across renameat2.
    let rc = unsafe {
        libc::renameat2(
            parent.as_raw_fd(),
            from.as_ptr(),
            parent.as_raw_fd(),
            to.as_ptr(),
            flags,
        )
    };
    if rc != 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    parent.sync_all()?;
    Ok(())
}

fn apply(source: &Home, copy: &Home, relative: &Path, token: &str) -> Result<Value> {
    let plan = inspect(source, copy, relative)?;
    let change = plan.change.ok_or("Копия уже подготовлена.")?;
    ensure(plan.summary["confirmation"] == token, CHANGED)?;
    let parent = copy.folder(&change.folder)?;
    ensure(json!(stamp(&parent)?) == plan.summary["folder"], CHANGED)?;
    if let Some(bytes) = &change.replacement {
        let saved = change.folder.join(&change.new);
        if !exists(&saved)? {
            let pinned =
                PathBuf::from(format!("/proc/self/fd/{}", parent.as_raw_fd())).join(&change.new);
            store::create(&pinned, bytes)?;
            parent.sync_all()?;
        }
        copy.matches(&saved, bytes)?;
    }
    ensure(
        inspect(source, copy, relative)?.summary == plan.summary,
        CHANGED,
    )?;
    rename_at(
        &parent,
        &change.old,
        &change.new,
        change.replacement.is_some(),
    )?;
    let checked = inspect(source, copy, relative)?;
    ensure(checked.change.is_none(), CHANGED)?;
    Ok(checked.summary)
}

fn run() -> Result<Value> {
    // SAFETY: getuid only reads the real user ID.
    ensure(
        uid() != 0 && uid() == unsafe { libc::getuid() },
        "Нужен обычный пользователь.",
    )?;
    let args: Vec<_> = std::env::args_os()
        .skip(1)
        .map(|s| s.into_string().map_err(|_| BAD_NAME))
        .collect::<std::result::Result<_, _>>()?;
    let args: Vec<_> = args.iter().map(String::as_str).collect();
    let (token, target, file) = match args.as_slice() {
        ["plan", "--", target, file] => (None, *target, *file),
        ["apply", "--accept", token, "--", target, file] => (Some(*token), *target, *file),
        _ => return Err("transfer plan | apply --accept КОД -- КОПИЯ_HOME ПУТЬ_К_EXE".into()),
    };
    let home = std::env::var_os("HOME").ok_or("Не задан HOME.")?;
    let source = Home::open(Path::new(&home))?;
    let copy = Home::open(Path::new(target))?;
    let relative = Path::new(file);
    match token {
        Some(ticket) => apply(&source, &copy, relative, ticket),
        None => Ok(inspect(&source, &copy, relative)?.summary),
    }
}

fn main() {
    match run() {
        Ok(data) => println!("{data}"),
        Err(err) => {
            eprintln!("transfer: {err}");
            std::process::exit(1);
        }
    }
}

#[cfg(test)]
#[path = "../transfer/tests.rs"]
mod tests;
