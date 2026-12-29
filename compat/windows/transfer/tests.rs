use super::*;
use std::fs::{self, DirBuilder};
use std::os::unix::fs::{DirBuilderExt, symlink};
use std::sync::atomic::{AtomicU64, Ordering};

const FOLDER: &str = "Downloads/Игра 1/Game.exe";
const SINGLE: &str = "Downloads/Программа.exe";
const INSTALLED: &str = "Windows Apps/Программа/Game.exe";

struct Mount(PathBuf);

impl Mount {
    fn new(parent: &str) -> Result<Self> {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        let path = Path::new(parent).canonicalize()?.join(format!(
            "neko-transfer-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        DirBuilder::new().mode(0o700).create(&path)?;
        let fixture = Self(path);
        let base = fixture.0.join(local::BASE);
        for folder in [
            base.join("profiles"),
            base.join("library"),
            fixture.0.join(".local/share/applications"),
        ] {
            DirBuilder::new()
                .mode(0o700)
                .recursive(true)
                .create(folder)?;
        }
        store::create(&base.join("lock"), b"")?;
        Ok(fixture)
    }
}

impl Drop for Mount {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

struct Fixture {
    old: Home,
    new: Home,
    _roots: [Mount; 2],
}

impl Fixture {
    fn make() -> Result<Self> {
        let roots = [Mount::new("/tmp")?, Mount::new("/dev/shm")?];
        Ok(Self {
            old: Home::open(&roots[0].0)?,
            new: Home::open(&roots[1].0)?,
            _roots: roots,
        })
    }

    fn program(&self, relative: &str, data: &[u8]) -> Result<String> {
        let path = Path::new(relative);
        let installed = path.starts_with("Windows Apps");
        for home in [&self.old, &self.new] {
            let full = home.path.join(path);
            DirBuilder::new()
                .mode(0o700)
                .recursive(true)
                .create(full.parent().unwrap())?;
            store::create(&full, &formats::tests::pe())?;
        }
        let app = self.old.program(path)?;
        let exe = path.file_name().unwrap().to_str().unwrap();
        let identity = local::inspect(&app, exe)?.identity;
        let mut label = app.identity.clone();
        if installed {
            let name = "Программа";
            label = key(json!(["install", name]));
            let record = json!({"schema":1,"id":label,"name":name,"exe":exe,"tree":app.digest(),"identity":app.identity});
            let menu = format!(
                "[Desktop Entry]\nType=Application\nName=Программа\nIcon=application-x-executable\nExec=/usr/local/bin/neko-windows-open --local {label}\nTerminal=false\nCategories=Utility;\n"
            );
            for home in [&self.old, &self.new] {
                store::create(
                    &home.base.join("library").join(format!("{label}.json")),
                    &serde_json::to_vec(&record)?,
                )?;
                store::create(
                    &home
                        .path
                        .join(".local/share/applications")
                        .join(format!("neko-local-{label}.desktop")),
                    menu.as_bytes(),
                )?;
            }
        }
        let slot = key(json!(["local-1", installed, label, identity]));
        for home in [&self.old, &self.new] {
            let profile = home.base.join("profiles").join(&slot);
            store::directory(&profile)?;
            store::create(&profile.join("level.txt"), data)?;
        }
        Ok(slot)
    }

    fn plan(&self, path: &str) -> Result<Plan> {
        inspect(&self.old, &self.new, Path::new(path))
    }

    fn confirm(&self, path: &str, plan: &Plan) -> Result<Value> {
        apply(
            &self.old,
            &self.new,
            Path::new(path),
            plan.summary["confirmation"].as_str().unwrap(),
        )
    }
}

#[test]
fn copies_stay_independent_and_the_original_is_unchanged() -> Result<()> {
    let pair = Fixture::make()?;
    let twin = "Downloads/Игра 2/Game.exe";
    let level_a = pair.program(FOLDER, b"A")?;
    let level_b = pair.program(twin, b"B")?;
    let a = pair.plan(FOLDER)?;
    let b = pair.plan(twin)?;
    assert_eq!(a.summary["sha256"], b.summary["sha256"]);
    assert_ne!(a.summary["new_profile"], b.summary["new_profile"]);
    assert!(pair.confirm(twin, &a).is_err());
    let done = pair.confirm(FOLDER, &a)?;
    assert_eq!(done["state"], "current");
    assert_ne!(done["new_profile"], level_a);
    assert!(pair.confirm(FOLDER, &a).is_err());
    let level = |home: &Home, id: &str| home.base.join("profiles").join(id).join("level.txt");
    assert_eq!(fs::read(level(&pair.old, &level_a))?, b"A");
    assert_eq!(
        fs::read(level(&pair.new, done["new_profile"].as_str().unwrap()))?,
        b"A"
    );
    assert_eq!(fs::read(level(&pair.new, &level_b))?, b"B");
    assert_eq!(pair.plan(twin)?.summary, b.summary);
    Ok(())
}

#[test]
fn loose_exe_never_reads_its_neighbours() -> Result<()> {
    let pair = Fixture::make()?;
    pair.program(SINGLE, b"12")?;
    let plan = pair.plan(SINGLE)?;
    symlink(
        "/nonexistent",
        pair.new.path.join("Downloads/другая программа.exe"),
    )?;
    assert_eq!(pair.confirm(SINGLE, &plan)?["state"], "current");
    Ok(())
}

#[test]
fn a_new_profile_or_changed_files_cancel_approval() -> Result<()> {
    let pair = Fixture::make()?;
    let id = pair.program(FOLDER, b"original")?;
    let plan = pair.plan(FOLDER)?;
    let level = pair.new.base.join("profiles").join(&id).join("level.txt");
    let other = pair
        .new
        .base
        .join("profiles")
        .join(plan.summary["new_profile"].as_str().unwrap());
    store::directory(&other)?;
    store::create(&other.join("other.txt"), b"newer")?;
    assert!(pair.confirm(FOLDER, &plan).is_err());
    assert_eq!(fs::read(other.join("other.txt"))?, b"newer");
    assert_eq!(fs::read(&level)?, b"original");
    fs::rename(&other, pair.new.path.join("protected"))?;
    let asset = pair.new.path.join(FOLDER).with_file_name("data.ini");
    store::create(&asset, b"different")?;
    assert!(pair.confirm(FOLDER, &plan).is_err());
    fs::remove_file(asset)?;
    fs::write(&level, b"edited")?;
    assert!(pair.confirm(FOLDER, &plan).is_err());
    fs::write(
        pair.old.base.join("profiles").join(id).join("level.txt"),
        b"edited",
    )?;
    assert!(pair.confirm(FOLDER, &plan).is_err());
    assert_eq!(fs::read(level)?, b"edited");
    Ok(())
}

#[test]
fn installed_record_keeps_a_recoverable_copy_and_the_same_profile() -> Result<()> {
    let pair = Fixture::make()?;
    let profile = pair.program(INSTALLED, b"installed")?;
    let plan = pair.plan(INSTALLED)?;
    let change = plan.change.as_ref().unwrap();
    let target = change.folder.join(&change.old);
    let backup = change.folder.join(&change.new);
    let original = fs::read(&target)?;
    // Simulate interruption after staging a complete receipt, before renameat2.
    store::create(&backup, change.replacement.as_ref().unwrap())?;
    let done = pair.confirm(INSTALLED, &plan)?;
    assert_eq!(done["state"], "current");
    assert_eq!(done["new_profile"], profile);
    assert_eq!(fs::read(backup)?, original);
    assert_eq!(
        fs::read(pair.old.base.join("library").join(&change.old))?,
        original
    );
    assert_ne!(fs::read(target)?, original);
    assert_eq!(pair.plan(INSTALLED)?.summary, done);
    Ok(())
}

#[test]
fn altered_menu_unknown_backup_and_pending_work_are_refused() -> Result<()> {
    let pair = Fixture::make()?;
    pair.program(INSTALLED, b"installed")?;
    let plan = pair.plan(INSTALLED)?;
    let change = plan.change.as_ref().unwrap();
    let archive = change.folder.join(&change.new);
    store::create(&archive, b"someone else's file")?;
    assert!(pair.confirm(INSTALLED, &plan).is_err());
    assert_eq!(fs::read(&archive)?, b"someone else's file");
    fs::remove_file(archive)?;
    let pending = pair.old.base.join("pending.json");
    store::create(&pending, b"unknown")?;
    assert!(pair.plan(INSTALLED).is_err());
    fs::remove_file(pending)?;
    let app = fs::read_dir(pair.new.path.join(".local/share/applications"))?
        .next()
        .unwrap()?
        .path();
    fs::write(&app, b"[Desktop Entry]\nExec=unexpected\n")?;
    assert!(pair.confirm(INSTALLED, &plan).is_err());
    Ok(())
}

#[test]
fn both_locks_and_private_paths_are_mandatory() -> Result<()> {
    let pair = Fixture::make()?;
    let id = pair.program(FOLDER, b"ok")?;
    for home in [&pair.old, &pair.new] {
        assert!(Home::open(&home.path).is_err());
    }
    for bad in [
        "Downloads//Игра 1/Game.exe",
        "Downloads/./Игра 1/Game.exe",
        "../Downloads/Game.exe",
        "/etc/passwd",
        "Windows Apps/folder/sub/Game.exe",
    ] {
        assert!(pair.plan(bad).is_err());
    }
    let file = pair.new.base.join("profiles").join(&id).join("level.txt");
    fs::hard_link(&file, pair.new.path.join("linked"))?;
    assert!(pair.plan(FOLDER).is_err());
    fs::remove_file(&file)?;
    symlink(pair.new.path.join("linked"), &file)?;
    assert!(pair.plan(FOLDER).is_err());
    Ok(())
}

#[test]
fn identical_executable_data_is_never_imported_as_progress() -> Result<()> {
    let pair = Fixture::make()?;
    pair.program(FOLDER, b"MZunexpected")?;
    assert!(pair.plan(FOLDER).is_err());
    Ok(())
}
