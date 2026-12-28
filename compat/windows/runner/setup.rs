//! User-scoped QA installation. One durable selection points at complete,
//! verified releases. No Linux restart, system-wide DLLs, or Wine reset.
use crate::packages::{self, Input};
use crate::store::*;
use serde_json::{Value, json};
use std::fs::{self, File};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

pub const HELP: &str = "Изолированный комплект NekoOS QA
  neko setup plan -- ФАЙЛ
  neko setup apply --accept СУММА [--allow-component SHA256] -- ФАЙЛ
  neko app list
  neko app show|open ID
  neko app plan ДЕЙСТВИЕ ID
  neko app ДЕЙСТВИЕ --accept СУММА ID
Действия: resume, recover, rollback, remove. Личные документы остаются в профиле.";

fn ticket(value: Value) -> Result<Value> {
    Ok(json!(hash(&serde_json::to_vec(&value)?)))
}

fn accept(value: &Value, token: &str) -> Result<()> {
    ensure(
        value.as_str() == Some(token),
        "Действие недоступно или план изменился. Откройте его заново.",
    )
}

fn pending(store: &Store) -> Result<Value> {
    let path = store.root.join("pending.json");
    if !exists(&path)? {
        return Ok(Value::Null);
    }
    let p: Value = serde_json::from_slice(&read(&path, 4096)?)?;
    ensure(
        p["schema"] == 1
            && p["id"] == store.id
            && p["serial"].as_u64().is_some()
            && p["version"]
                .as_str()
                .is_some_and(|v| valid_version(&store.id, v))
            && matches!(
                p["phase"].as_str(),
                Some(
                    "preparing"
                        | "installing"
                        | "restart"
                        | "checking"
                        | "publishing"
                        | "rollback"
                        | "removing"
                )
            ),
        "Повреждена запись установки. Программы и документы сохранены.",
    )?;
    Ok(p)
}

fn journal(store: &Store, state: &Value, version: &str, phase: &str) -> Result<()> {
    let p =
        json!({"schema":1,"id":store.id,"serial":state["serial"],"version":version,"phase":phase});
    atomic(&store.root.join("pending.json"), &serde_json::to_vec(&p)?)
}

fn finish(store: &Store) -> Result<()> {
    store.reconcile()?;
    store.clear_stage()?;
    for name in [
        ".pending.json.new",
        ".selection.json.new",
        ".menu.new",
        "pending.json",
    ] {
        discard(&store.root.join(name))?;
    }
    sync(&store.root)
}

// Measure only release and cache files. Never recurse into personal data or
// follow links. Fail before removal if something else occupies the directory.
fn files(path: &Path, valid: impl Fn(&str) -> bool) -> Result<Vec<(String, u64)>> {
    let mut list = vec![];
    if exists(path)? {
        directory(path)?;
        for entry in fs::read_dir(path)? {
            let entry = entry?;
            let name = entry
                .file_name()
                .into_string()
                .map_err(|_| "Неизвестный файл приложения.")?;
            let m = entry.path().symlink_metadata()?;
            ensure(
                valid(&name)
                    && m.is_file()
                    && m.uid() == uid()
                    && m.nlink() == 1
                    && list.len() < 32,
                "В папке программы есть посторонние файлы. Удаление и замена остановлены.",
            )?;
            list.push((name, m.len()));
        }
    }
    list.sort();
    Ok(list)
}

fn inventory(store: &Store) -> Result<Value> {
    let mut versions = vec![];
    let mut size = 0u64;
    let mut known = std::collections::BTreeSet::new();
    for row in packages::catalog()?.iter().filter(|r| r["id"] == store.id) {
        for spec in [&row["msi"], &row["files"]["NekoSupport.dll"]] {
            if let Some(key) = spec["sha256"].as_str() {
                known.insert(key.to_owned());
            }
        }
        let v = row["version"].as_str().unwrap();
        let path = store.version(v)?;
        if exists(&path)? {
            let entries = files(&path, |s| row["files"].get(s).is_some())?;
            for (_, n) in &entries {
                size = size.saturating_add(*n);
            }
            versions.push(
                json!({"version":v,"valid":packages::verified_folder(&path,row),"files":entries}),
            );
        }
    }
    let cache = files(&store.root.join("cache"), |key| known.contains(key))?;
    let cache_bytes = cache
        .iter()
        .fold(0u64, |sum, (_, n)| sum.saturating_add(*n));
    Ok(json!({"versions":versions,"cache":cache,"program_bytes":size,"cache_bytes":cache_bytes}))
}

fn show(store: &Store) -> Result<Value> {
    let s = store.selection()?;
    Ok(
        json!({"schema":1,"id":store.id,"current":s["current"],"previous":s["previous"],
       "serial":s["serial"],"pending":pending(store)?,"menu":store.menu_matches()?,
       "document_present":exists(&store.document())?,"inventory":inventory(store)?}),
    )
}

fn plan(store: &Store, source: &Input) -> Result<Value> {
    let row = &source.record;
    let info = show(store)?;
    let req = source.requirements(store)?;
    let action = if info["current"].is_null() {
        "install"
    } else if info["current"] == row["version"] {
        "reinstall"
    } else if row["version"] == "1.0" {
        "downgrade"
    } else {
        "update"
    };
    let reason = if !info["pending"].is_null() {
        Some("Сначала завершите или отмените предыдущую установку.")
    } else if req["space_ok"] != true {
        Some("Недостаточно места для временной среды и файлов программы.")
    } else if req["runtime_available"] != true {
        Some("Требуется проверенная версия Wine.")
    } else {
        None
    };
    let mut fixed = req.clone();
    fixed.as_object_mut().unwrap().remove("free_bytes");
    let confirmation = if reason.is_none() {
        ticket(json!([
            "neko-setup-v1",
            store.home,
            action,
            source.kind,
            source.stamp,
            row,
            info,
            fixed
        ]))?
    } else {
        Value::Null
    };
    Ok(
        json!({"schema":1,"id":store.id,"action":action,"kind":source.kind,"version":row["version"],
        "architecture":row["arch"],"publisher":row["publisher"],"sha256":source.stamp[1],
        "requirements":req,"installed":info,"confirmation":confirmation,"reason":reason}),
    )
}

fn verified(store: &Store, version: &str) -> Result<()> {
    let row = packages::release(&store.id, version)?;
    ensure(
        packages::verified_folder(&store.version(version)?, &row),
        "Файлы программы изменились. Переустановите её или вернитесь к предыдущей версии.",
    )
}

fn activate(store: &Store, guard: &File, state: &Value, row: &Value) -> Result<Value> {
    let version = row["version"].as_str().unwrap();
    let output = store.root.join("stage/output");
    ensure(
        packages::verified_folder(&output, row),
        "Неполная копия. Отмените прерванную установку.",
    )?;
    journal(store, state, version, "checking")?;
    packages::documents(&store.root.join("stage/check"), packages::EDITED)?;
    packages::run(store, guard, version, "verify")?;
    ensure(
        packages::verified_folder(&output, row),
        "Файлы изменились при проверке.",
    )?;
    packages::documents(&store.root.join("documents"), packages::ORIGINAL)?;
    store.menu_matches()?;
    journal(store, state, version, "publishing")?;
    publish(&output, &store.version(version)?)?;
    let backup = if state["current"] == version {
        &state["previous"]
    } else {
        &state["current"]
    };
    store.select(state, &row["version"], backup)?;
    finish(store)?;
    Ok(json!({"result":"installed","version":version,"id":store.id,"previous":backup}))
}

fn apply(store: &Store, guard: &File, source: &Input, token: &str) -> Result<Value> {
    let next = plan(store, source)?;
    accept(&next["confirmation"], token)?;
    let state = store.selection()?;
    let version = source.record["version"].as_str().unwrap();
    ensure(
        !exists(&store.root.join("stage"))?,
        "Осталась незавершённая подготовка.",
    )?;
    journal(store, &state, version, "preparing")?;
    directory(&store.root.join("stage"))?;
    source.stage(store, &next["requirements"])?;
    journal(store, &state, version, "installing")?;
    let code = packages::run(store, guard, version, &source.kind)?;
    if code == 1223 {
        finish(store)?;
        return Ok(json!({"result":"cancelled","win32":code,"id":store.id}));
    }
    packages::complete(store, &source.record)?;
    if code == 3010 {
        sync(&store.root.join("stage/output"))?;
        sync(&store.root.join("stage"))?;
        journal(store, &state, version, "restart")?;
        return Ok(json!({"result":"restart","win32":code,"id":store.id,"reboot_linux":false}));
    }
    activate(store, guard, &state, &source.record)
}

fn management(store: &Store, action: &str) -> Result<Value> {
    let info = show(store)?;
    let p = &info["pending"];
    let allowed = match action {
        "resume" => p["phase"] == "restart" && p["serial"] == info["serial"],
        "recover" => !p.is_null() || info["menu"].as_bool() == Some(info["current"].is_null()),
        "rollback" => p.is_null() && !info["previous"].is_null(),
        "remove" => p.is_null() && !info["current"].is_null(),
        _ => return Err("Неизвестное действие.".into()),
    };
    ensure(allowed, "Это действие сейчас недоступно.")?;
    if action == "rollback" {
        verified(store, info["previous"].as_str().unwrap())?;
    }
    if action == "resume" {
        let row = packages::release(&store.id, p["version"].as_str().unwrap())?;
        ensure(
            packages::verified_folder(&store.root.join("stage/output"), &row),
            "Неполная копия. Отмените прерванную установку.",
        )?;
        ensure(
            free(&store.root)? >= packages::RESERVE,
            "Недостаточно места для проверки.",
        )?;
    }
    let confirmation = ticket(json!(["neko-app-v1", store.home, action, info]))?;
    Ok(
        json!({"schema":1,"id":store.id,"action":action,"installed":info,"confirmation":confirmation,
              "keep_documents":true}),
    )
}

fn prune(store: &Store) -> Result<()> {
    let state = store.selection()?;
    let inv = inventory(store)?;
    for item in inv["versions"].as_array().unwrap() {
        let version = &item["version"];
        if version == &state["current"] || version == &state["previous"] {
            continue;
        }
        let path = store.version(version.as_str().unwrap())?;
        for entry in item["files"].as_array().unwrap() {
            discard(&path.join(entry[0].as_str().unwrap()))?;
        }
        fs::remove_dir(&path)?;
        sync(path.parent().unwrap())?;
    }
    if state["current"].is_null() {
        let cache = store.root.join("cache");
        for entry in inv["cache"].as_array().unwrap() {
            discard(&cache.join(entry[0].as_str().unwrap()))?;
        }
        sync(&cache)?;
    }
    Ok(())
}

fn manage(store: &Store, guard: &File, action: &str, token: &str) -> Result<Value> {
    let review = management(store, action)?;
    accept(&review["confirmation"], token)?;
    let state = store.selection()?;
    match action {
        "resume" => {
            let p = pending(store)?;
            let row = packages::release(&store.id, p["version"].as_str().unwrap())?;
            return activate(store, guard, &state, &row);
        }
        "recover" => {
            prune(store)?;
        }
        "remove" => {
            journal(
                store,
                &state,
                state["current"].as_str().unwrap(),
                "removing",
            )?;
            store.select(&state, &Value::Null, &Value::Null)?;
            prune(store)?;
        }
        "rollback" => {
            journal(
                store,
                &state,
                state["previous"].as_str().unwrap(),
                "rollback",
            )?;
            store.select(&state, &state["previous"], &state["current"])?;
        }
        _ => return Err("Неизвестное действие.".into()),
    }
    finish(store)?;
    Ok(json!({"result":action,"installed":show(store)?}))
}

fn consent(req: &Value, component: Option<&str>) -> Result<()> {
    ensure(
        match &req["consent"] {
            Value::Null => component.is_none(),
            item => component.is_some() && item["sha256"].as_str() == component,
        },
        "Для этой загрузки подтвердите отдельный компонент из плана.",
    )
}

fn setup(file: &str, acceptance: Option<&str>, component: Option<&str>) -> Result<Value> {
    let source = Input::from_file(Path::new(file))?;
    let store = Store::new(source.record["id"].as_str().unwrap())?;
    let review = plan(&store, &source)?;
    if let Some(token) = acceptance {
        accept(&review["confirmation"], token)?;
        consent(&review["requirements"], component)?;
        let guard = store.lock()?;
        let source = Input::from_file(Path::new(file))?;
        return apply(&store, &guard, &source, token);
    }
    Ok(review)
}

pub fn dispatch(args: &[String]) -> Result<u8> {
    let args: Vec<_> = args.iter().map(String::as_str).collect();
    let result = match args.as_slice() {
        ["setup", "plan", "--", file] => setup(file, None, None)?,
        ["setup", "apply", "--accept", token, "--", file] => setup(file, Some(token), None)?,
        [
            "setup",
            "apply",
            "--accept",
            token,
            "--allow-component",
            sha,
            "--",
            file,
        ] => setup(file, Some(token), Some(sha))?,
        ["app", "list"] => {
            let mut rows = vec![];
            for id in IDS {
                let s = Store::new(id)?;
                if exists(&s.root)? {
                    rows.push(show(&s)?);
                }
            }
            json!({"schema":1,"applications":rows})
        }
        ["app", "show", id] => show(&Store::new(id)?)?,
        ["app", "open", id] => {
            let store = Store::new(id)?;
            let state = store.selection()?;
            ensure(!state["current"].is_null(), "Программа не установлена.")?;
            let guard = store.lock()?;
            ensure(store.selection()? == state, "Изменилась выбранная версия.")?;
            let version = state["current"].as_str().unwrap();
            verified(&store, version)?;
            packages::run(&store, &guard, version, "open")?;
            json!({"result":"closed","id":id,"version":version})
        }
        ["app", "plan", action, id] => management(&Store::new(id)?, action)?,
        ["app", action, "--accept", token, id] => {
            let store = Store::new(id)?;
            accept(&management(&store, action)?["confirmation"], token)?;
            let guard = store.lock()?;
            manage(&store, &guard, action, token)?
        }
        _ => return Err(HELP.into()),
    };
    println!("{result}");
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn component_approval_is_specific_and_not_carried_forward() {
        let sha = hash(b"optional");
        let req = json!({"consent":{"sha256":sha}});
        assert!(consent(&req, None).is_err());
        assert!(consent(&req, Some(&hash(b"different"))).is_err());
        assert!(consent(&req, Some(&sha)).is_ok());
        let cached = json!({"consent":null});
        assert!(consent(&cached, Some(&sha)).is_err());
        assert!(consent(&cached, None).is_ok());
    }

    #[test]
    fn ticket_cannot_be_reused_across_actions_or_generations() {
        let issue = |op: &str, serial: u64| {
            ticket(json!(["neko-app-v1","/home/neko",op,{"serial":serial}])).unwrap()
        };
        let value = issue("rollback", 3);
        let token = value.as_str().unwrap();
        assert!(accept(&issue("rollback", 3), token).is_ok());
        assert!(accept(&issue("rollback", 4), token).is_err());
        assert!(accept(&issue("remove", 3), token).is_err());
        assert!(accept(&Value::Null, "").is_err());
    }
}
