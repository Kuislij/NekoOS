//! Test-only provider for a component owned by the project. Its inputs are
//! pinned at build time, outside the application. No discovery, downloads,
//! executable loading, vendor DLLs or user-supplied catalogues.
use crate::{Result, ensure, image, read_inputs, store};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::ffi::OsString;
use std::fs;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};

const CATALOG: &[u8] = include_bytes!("../fixtures/approved.json");
const RESERVE: u64 = 128 * 1024;
const HELP: &str = "qa plan ПРОФИЛЬ v1|v2|rollback|remove -- EXE\nqa apply ПРОФИЛЬ ДЕЙСТВИЕ --accept КОД --terms КОД -- EXE";

#[derive(Serialize, Deserialize, PartialEq, Debug, Clone)]
#[serde(deny_unknown_fields)]
struct State {
    profile: String,
    arch: String,
    program: String,
    active: String,
    previous: Option<String>,
}

struct Provider {
    root: PathBuf,
    media: PathBuf,
    catalog: Value,
}

struct Plan {
    summary: Value,
    target: PathBuf,
    state: Option<State>,
    expected: String,
    image: Vec<u8>,
}

fn text<'a>(object: &'a Value, key: &str) -> Result<&'a str> {
    object[key]
        .as_str()
        .ok_or_else(|| "Неполная запись каталога.".into())
}

fn key_valid(value: &str) -> bool {
    (1..=48).contains(&value.len())
        && value
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

fn owned(dir: &Path) -> Result<()> {
    let m = dir.symlink_metadata()?;
    ensure(
        m.is_dir()
            && dir.canonicalize()? == dir
            && m.uid() == store::uid()
            && m.mode() & 0o077 == 0,
        "Нужна личная папка тестового профиля.",
    )
}

impl Provider {
    fn open(root: PathBuf, media: PathBuf) -> Result<Self> {
        for dir in [&root, &root.join("profiles"), &root.join("cache")] {
            owned(dir)?;
        }
        let catalog: Value = serde_json::from_slice(CATALOG)?;
        ensure(
            catalog["schema"] == 1
                && catalog["scope"] == "offline-qa"
                && catalog["library"] == "NoteMath.dll",
            "Неизвестный каталог компонентов.",
        )?;
        Ok(Self {
            root,
            media,
            catalog,
        })
    }

    fn digest(&self, arch: &str, version: &str) -> Result<&str> {
        ensure(
            matches!(arch, "x86" | "x64") && matches!(version, "v1" | "v2"),
            "Нет такой версии компонента.",
        )?;
        let key = format!("{arch}/{version}/NoteMath.dll");
        text(&self.catalog["fixture"]["outputs"], &key)
    }

    fn component(&self, path: &Path, arch: &str, expected: &str, cached: bool) -> Result<Vec<u8>> {
        let m = path.symlink_metadata()?;
        ensure(
            m.is_file()
                && m.nlink() == 1
                && (if cached {
                    m.uid() == store::uid() && m.mode() & 0o777 == 0o444
                } else {
                    m.mode() & 0o022 == 0
                }),
            "Неверные права файла компонента.",
        )?;
        let data = store::read(path, store::MAX)?;
        ensure(
            self.catalog["bytes"][arch] == data.len() && store::hash(&data) == expected,
            "Файл компонента повреждён. Профиль не изменён.",
        )?;
        let pe = image::inspect(&data)?;
        ensure(
            pe.arch == arch && pe.dll,
            "Неверная архитектура компонента.",
        )?;
        Ok(data)
    }

    fn current(&self, path: &Path, name: &str, arch: &str, program: &str) -> Result<Option<State>> {
        if !store::exists(path)? {
            return Ok(None);
        }
        owned(path)?;
        ensure(
            fs::read_dir(path)?.count() == 3,
            "Посторонние файлы в профиле. Данные не изменены.",
        )?;
        let existing: State =
            serde_json::from_slice(&store::read(&path.join("state.json"), 4096)?)?;
        ensure(
            existing.profile == name && existing.arch == arch && existing.program == program,
            "Профиль занят другой программой.",
        )?;
        let expected = self.digest(arch, &existing.active)?;
        if let Some(old) = &existing.previous {
            self.digest(arch, old)?;
        }
        self.component(&path.join("NoteMath.dll"), arch, expected, true)?;
        let exe = path.join("Editor.exe");
        let meta = exe.symlink_metadata()?;
        ensure(
            meta.uid() == store::uid()
                && meta.nlink() == 1
                && meta.mode() & 0o777 == 0o444
                && store::hash(&store::read(&exe, store::MAX)?) == program,
            "Установленная программа изменилась.",
        )?;
        Ok(Some(existing))
    }

    fn plan(&self, name: &str, action: &str, program: &Path) -> Result<Plan> {
        ensure(key_valid(name), "Нужен короткий идентификатор профиля.")?;
        let selected = read_inputs(&[program.to_owned()])?
            .into_values()
            .next()
            .ok_or(HELP)?;
        let pe = image::inspect(&selected.bytes)?;
        let arch = pe.arch;
        let editor = format!("{arch}/Editor.exe");
        ensure(
            !pe.dll
                && text(&self.catalog["fixture"]["outputs"], &editor)? == selected.hash
                && pe
                    .imports
                    .contains(&("notemath.dll".to_owned(), "delay-load")),
            "Для этой программы нет проверенного способа установки компонента.",
        )?;
        let target = self.root.join("profiles").join(name);
        let old = self.current(&target, name, arch, &selected.hash)?;
        let mut cached = false;
        let mut expected = String::new();
        let state = if action == "remove" {
            ensure(old.is_some(), "Нечего удалять.")?;
            None
        } else {
            let version = if action == "rollback" {
                old.as_ref()
                    .and_then(|s| s.previous.as_deref())
                    .ok_or("Нет предыдущего набора.")?
            } else {
                action
            };
            expected = self.digest(arch, version)?.to_owned();
            let cache = self.root.join("cache").join(&expected);
            cached = store::exists(&cache)?;
            if cached {
                self.component(&cache, arch, &expected, true)?;
            }
            ensure(
                cached || action != "rollback",
                "Нет проверенной копии для возврата.",
            )?;
            let previous = old.as_ref().and_then(|s| {
                if s.active == version {
                    s.previous.clone()
                } else {
                    Some(s.active.clone())
                }
            });
            Some(State {
                profile: name.to_owned(),
                arch: arch.to_owned(),
                program: selected.hash.clone(),
                active: version.to_owned(),
                previous,
            })
        };
        let removing = state.is_none();
        let size = if removing {
            0
        } else {
            self.catalog["bytes"][arch]
                .as_u64()
                .ok_or("Не указан размер.")?
        };
        let transfer = if cached { 0 } else { size };
        let needed = if removing {
            0
        } else {
            RESERVE + selected.bytes.len() as u64 + size + transfer
        };
        let terms = if removing {
            "-"
        } else {
            text(&self.catalog, "terms")?
        };
        let mut summary = json!({
            "schema":1,"profile":name,"action":action,"before":old,"after":state,"program":selected.hash,
            "arch":arch,"source":if removing {"none"}else if cached {"cache"}else{"offline-qa-media"},
            "bytes":size,"transfer":transfer,"required":needed,"library":"NoteMath.dll","sha256":expected,
            "catalog":store::hash(CATALOG),"network":false,"terms":terms,
            "terms_id":if removing {"-".to_owned()}else{store::hash(terms.as_bytes())}
        });
        let token = store::hash(&serde_json::to_vec(&summary)?);
        summary["confirmation"] = json!(token);
        summary["enough"] = json!(store::free(&self.root)? >= needed);
        Ok(Plan {
            summary,
            target,
            state,
            expected,
            image: selected.bytes,
        })
    }

    // Only the three files created by the provider may be reclaimed after an
    // interrupted import or an atomic exchange. No recursive deletion.
    fn reclaim(&self, stage: &Path) -> Result<()> {
        if store::exists(stage)? {
            owned(stage)?;
            let files = fs::read_dir(stage)?.collect::<std::io::Result<Vec<_>>>()?;
            for item in &files {
                let m = item.path().symlink_metadata()?;
                ensure(
                    matches!(
                        item.file_name().to_str(),
                        Some("Editor.exe" | "NoteMath.dll" | "state.json" | "import")
                    ) && m.is_file()
                        && m.uid() == store::uid()
                        && m.nlink() == 1,
                    "Неизвестные данные во временной папке.",
                )?;
            }
            for item in files {
                store::discard(&item.path())?;
            }
            fs::remove_dir(stage)?;
            store::sync(&self.root)?;
        }
        Ok(())
    }

    fn immutable(path: &Path, data: &[u8]) -> Result<()> {
        store::create(path, data)?;
        fs::set_permissions(path, fs::Permissions::from_mode(0o444))?;
        fs::File::open(path)?.sync_all()?;
        Ok(())
    }

    fn apply(
        &self,
        name: &str,
        action: &str,
        file: &Path,
        token: &str,
        terms: &str,
    ) -> Result<Value> {
        let _guard = store::acquire(&self.root)?;
        let plan = self.plan(name, action, file)?;
        ensure(
            plan.summary["confirmation"] == token,
            "План изменился. Проверьте набор повторно.",
        )?;
        ensure(
            plan.summary["terms_id"] == terms,
            "Нет согласия с условиями компонента.",
        )?;
        ensure(
            plan.summary["enough"] == true,
            "Недостаточно места для копии компонента.",
        )?;
        let stage = self.root.join("stage");
        self.reclaim(&stage)?;
        let result = self.commit(&plan, &stage);
        self.reclaim(&stage)?;
        result
    }

    fn commit(&self, plan: &Plan, stage: &Path) -> Result<Value> {
        let Some(state) = &plan.state else {
            store::move_new(&plan.target, stage)?;
            return Ok(json!({"result":"removed"}));
        };
        store::directory(stage)?;
        let cache = self.root.join("cache").join(&plan.expected);
        if plan.summary["source"] == "offline-qa-media" {
            let source = self.media.join(format!("{}.component", plan.expected));
            let original = self.component(&source, &state.arch, &plan.expected, false)?;
            let temp = stage.join("import");
            Self::immutable(&temp, &original)?;
            self.component(&temp, &state.arch, &plan.expected, true)?;
            store::move_new(&temp, &cache)?;
        }
        let verified = self.component(&cache, &state.arch, &plan.expected, true)?;
        Self::immutable(&stage.join("Editor.exe"), &plan.image)?;
        Self::immutable(&stage.join("NoteMath.dll"), &verified)?;
        store::create(&stage.join("state.json"), &serde_json::to_vec(state)?)?;
        store::sync(stage)?;
        ensure(
            self.current(stage, &state.profile, &state.arch, &state.program)?
                .as_ref()
                == Some(state),
            "Состав набора изменился.",
        )?;
        let before = self.current(&plan.target, &state.profile, &state.arch, &state.program)?;
        ensure(
            serde_json::to_value(before)? == plan.summary["before"],
            "Другой процесс изменил профиль.",
        )?;
        store::publish(stage, &plan.target)?;
        Ok(
            json!({"result":"installed","version":state.active,"architecture":state.arch,"sha256":plan.expected}),
        )
    }
}

pub fn dispatch(args: Vec<OsString>) -> Result<()> {
    // SAFETY: this reads the real uid, without changing credentials.
    ensure(
        store::uid() != 0 && store::uid() == unsafe { libc::getuid() },
        "Нужен обычный пользователь.",
    )?;
    let marker = store::trusted("components.json")?;
    ensure(
        store::read(&marker, 65536)? == CATALOG,
        "Компоненты доступны только на тестовом диске.",
    )?;
    let home = PathBuf::from(std::env::var_os("HOME").ok_or("Нет HOME.")?);
    let provider = Provider::open(home.join(".component-qa"), PathBuf::from(store::TRUST))?;
    let args = args
        .iter()
        .map(|s| s.to_str().ok_or(HELP))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    let record = match args.as_slice() {
        ["plan", name, action, "--", exe] => provider.plan(name, action, Path::new(exe))?.summary,
        [
            "apply",
            name,
            action,
            "--accept",
            token,
            "--terms",
            terms,
            "--",
            exe,
        ] => provider.apply(name, action, Path::new(exe), token, terms)?,
        _ => return Err(HELP.into()),
    };
    println!("{}", serde_json::to_string(&record)?);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{DirBuilderExt, symlink};
    use std::time::{SystemTime, UNIX_EPOCH};

    struct Folder(PathBuf);
    impl Drop for Folder {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn fixture() -> Result<(Folder, Provider)> {
        let path = std::env::temp_dir().canonicalize()?.join(format!(
            "neko-comp-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos()
        ));
        fs::DirBuilder::new().mode(0o700).create(&path)?;
        let folder = Folder(path.clone());
        for sub in ["profiles", "cache", "media"] {
            store::directory(&path.join(sub))?;
        }
        let provider = Provider::open(path.clone(), path.join("media"))?;
        Ok((folder, provider))
    }

    #[test]
    fn only_own_interrupted_files_are_reclaimable() -> Result<()> {
        let (_temp, qa) = fixture()?;
        let stage = qa.root.join("stage");
        store::directory(&stage)?;
        store::create(&stage.join("import"), b"partial")?;
        store::create(&stage.join("note.txt"), b"mine")?;
        assert!(qa.reclaim(&stage).is_err());
        assert_eq!(fs::read(stage.join("note.txt"))?, b"mine");
        symlink(stage.join("note.txt"), stage.join("NoteMath.dll"))?;
        assert!(qa.reclaim(&stage).is_err());
        fs::remove_file(stage.join("NoteMath.dll"))?;
        fs::remove_file(stage.join("note.txt"))?;
        qa.reclaim(&stage)?;
        assert!(!stage.exists());
        Ok(())
    }

    #[test]
    fn no_external_versions_or_relative_profile_paths() -> Result<()> {
        let (_temp, qa) = fixture()?;
        for bad in ["..", "../../", "a b", "a/b", "", "x:y", "таблица"] {
            assert!(!key_valid(bad));
        }
        assert!(qa.digest("x64", "3").is_err());
        assert!(qa.digest("x86", "latest").is_err());
        assert!(qa.digest("x86", "v1")? != qa.digest("x64", "v1")?);
        Ok(())
    }

    #[test]
    #[ignore = "requires the original MSVC kit via NEKO_COMPONENTS_KIT"]
    fn original_kit_rejects_bad_media_and_keeps_profiles_separate() -> Result<()> {
        let base = PathBuf::from(
            std::env::var_os("NEKO_COMPONENTS_KIT").ok_or("Set NEKO_COMPONENTS_KIT first")?,
        );
        for arch in ["x86", "x64"] {
            let (_temp, qa) = fixture()?;
            let src = base.join(arch);
            let exe = src.join("Editor.exe");
            let plan = |slot, action| -> Result<Value> { Ok(qa.plan(slot, action, &exe)?.summary) };
            let apply = |slot, action, p: &Value| {
                qa.apply(
                    slot,
                    action,
                    &exe,
                    p["confirmation"].as_str().unwrap(),
                    p["terms_id"].as_str().unwrap(),
                )
            };
            let first = plan("a", "v1")?;
            let token = text(&first, "confirmation")?;
            let terms = text(&first, "terms_id")?;
            assert!(qa.apply("a", "v1", &exe, token, "declined").is_err());
            assert!(qa.apply("a", "v2", &exe, token, terms).is_err());
            assert!(qa.apply("b", "v1", &exe, token, terms).is_err());
            let input = qa
                .media
                .join(format!("{}.component", qa.digest(arch, "v1")?));
            store::create(&input, b"broken")?;
            assert!(apply("a", "v1", &first).is_err());
            assert_eq!(fs::read_dir(qa.root.join("cache"))?.count(), 0);
            fs::write(&input, fs::read(src.join("v1/NoteMath.dll"))?)?;
            let stage = qa.root.join("stage");
            store::directory(&stage)?;
            store::create(&stage.join("import"), b"partial")?;
            apply("a", "v1", &first)?;
            assert!(!stage.exists());
            assert!(apply("a", "v1", &first).is_err());
            fs::remove_file(input)?;
            let second = plan("b", "v1")?;
            assert_eq!(second["source"], "cache");
            assert_eq!(second["transfer"], 0);
            apply("b", "v1", &second)?;
            let update = plan("a", "v2")?;
            assert!(apply("a", "v2", &update).is_err());
            assert_eq!(plan("a", "v2")?["before"]["active"], "v1");
            store::create(
                &qa.media
                    .join(format!("{}.component", qa.digest(arch, "v2")?)),
                &fs::read(src.join("v2/NoteMath.dll"))?,
            )?;
            apply("a", "v2", &update)?;
            assert_eq!(plan("a", "rollback")?["before"]["active"], "v2");
            assert_eq!(plan("b", "remove")?["before"]["active"], "v1");
            apply("a", "rollback", &plan("a", "rollback")?)?;
            apply("b", "remove", &plan("b", "remove")?)?;
            assert_eq!(plan("a", "remove")?["before"]["active"], "v1");
            assert!(!qa.root.join("profiles/b").exists());
            let cached = qa.root.join("cache").join(qa.digest(arch, "v2")?);
            fs::set_permissions(&cached, fs::Permissions::from_mode(0o600))?;
            fs::write(&cached, b"wrong")?;
            fs::set_permissions(&cached, fs::Permissions::from_mode(0o444))?;
            assert!(plan("a", "rollback").is_err());
            assert_eq!(plan("a", "remove")?["before"]["active"], "v1");
        }
        Ok(())
    }
}
