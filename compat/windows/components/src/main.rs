//! Offline inventory and optional review of candidate runtime packages.
//! Neither action changes a profile, executes input, or authorizes installation.
mod catalog;
mod declarations;
mod explain;
mod image;
#[cfg(feature = "qa-provider")]
mod provider;
#[cfg(feature = "qa-provider")]
#[allow(dead_code)]
#[path = "../../runner/store.rs"]
mod store;

use serde::Serialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const MIB: usize = 1024 * 1024;
const MAX_CONFIG: usize = 128 * 1024;
const HELP: &str = "neko-component-plan [explain|plan] -- ФАЙЛ [ФАЙЛ ...]\n\
neko-component-plan verify ИДЕНТИФИКАТОР АРХИВ\n\
Выберите EXE или DLL и нужные .manifest, .config и .runtimeconfig.json в одной папке.\n\
explain покажет варианты и условия, plan вернёт их в JSON. verify проверит выбранный файл по встроенному каталогу.\n\
Все действия выполняются без запуска, установки и загрузок.";

fn ensure(ok: bool, reason: &'static str) -> Result<()> {
    if !ok {
        return Err(reason.into());
    }
    Ok(())
}

#[derive(Clone, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize)]
struct Request {
    family: &'static str,
    component: String,
    architecture: String,
    requested_version: Option<String>,
    evidence: String,
}

#[derive(Default, Serialize)]
struct Facts {
    requirements: BTreeSet<Request>,
    unknown: BTreeSet<&'static str>,
}

impl Facts {
    fn add(
        &mut self,
        family: &'static str,
        component: &str,
        arch: &str,
        version: Option<&str>,
        source: &str,
    ) -> Result<()> {
        ensure(self.requirements.len() < 128, "Слишком много зависимостей.")?;
        for field in [component, arch, version.unwrap_or("-")] {
            ensure(
                !field.is_empty()
                    && field.len() <= 192
                    && !field
                        .chars()
                        .any(|c| c.is_control() || r#"\/:"#.contains(c)),
                "Недопустимое имя или версия компонента.",
            )?;
        }
        self.requirements.insert(Request {
            family,
            component: component.to_owned(),
            architecture: arch.to_owned(),
            requested_version: version.map(str::to_owned),
            evidence: source.to_owned(),
        });
        Ok(())
    }
}

struct Input {
    name: String,
    bytes: Vec<u8>,
    hash: String,
}

fn stamp(m: std::fs::Metadata) -> (u64, u64, u64, i64, i64, u64) {
    (
        m.dev(),
        m.ino(),
        m.len(),
        m.ctime(),
        m.ctime_nsec(),
        m.nlink(),
    )
}

fn read_inputs(paths: &[PathBuf]) -> Result<BTreeMap<String, Input>> {
    ensure(
        (1..=128).contains(&paths.len()),
        "Нужно от 1 до 128 файлов.",
    )?;
    let parent = |p: &Path| -> Result<PathBuf> {
        let dir = p.parent().ok_or("Укажите файл.")?;
        Ok(if dir.as_os_str().is_empty() {
            Path::new(".")
        } else {
            dir
        }
        .canonicalize()?)
    };
    let folder = parent(&paths[0])?;
    let dir = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW)
        .open(&folder)?;
    let anchor = PathBuf::from(format!("/proc/self/fd/{}", dir.as_raw_fd()));
    let mut inputs = BTreeMap::new();
    let mut bytes = 0;
    for path in paths {
        let name = path
            .file_name()
            .and_then(|s| s.to_str())
            .ok_or("Нужно имя в UTF-8.")?;
        let key = name.to_uppercase();
        ensure(
            parent(path)? == folder
                && !inputs.contains_key(&key)
                && !name.ends_with(['.', ' '])
                && !name.chars().any(|c| {
                    c.is_control()
                        || r#"\/:"#.contains(c)
                        || matches!(c,'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}')
                }),
            "Нужны однозначные имена в одной папке.",
        )?;
        let limit = if key.ends_with(".EXE") || key.ends_with(".DLL") {
            16 * MIB
        } else if key.ends_with(".CONFIG")
            || key.ends_with(".MANIFEST")
            || key.ends_with(".RUNTIMECONFIG.JSON")
        {
            MAX_CONFIG
        } else {
            return Err("Выберите EXE, DLL или файл конфигурации.".into());
        };
        let file = anchor.join(name);
        let before = file.symlink_metadata()?;
        ensure(
            before.is_file() && before.nlink() == 1 && before.len() <= limit as u64,
            "Нужен обычный файл допустимого размера без ссылок.",
        )?;
        let handle = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
            .open(&file)?;
        let original = stamp(before);
        ensure(
            stamp(handle.metadata()?) == original,
            "Изменение перед чтением.",
        )?;
        let data = bounded(&handle, limit)?;
        bytes += data.len();
        ensure(bytes <= 64 * MIB, "Общий лимит — 64 МиБ.")?;
        ensure(
            stamp(handle.metadata()?) == original
                && stamp(file.symlink_metadata()?) == original
                && data.len() as u64 == original.2,
            "Файл изменился при чтении.",
        )?;
        inputs.insert(
            key,
            Input {
                name: name.to_string(),
                hash: format!("{:x}", Sha256::digest(&data)),
                bytes: data,
            },
        );
    }
    Ok(inputs)
}

fn bounded(handle: &File, limit: usize) -> Result<Vec<u8>> {
    let mut data = Vec::new();
    handle.take((limit + 1) as u64).read_to_end(&mut data)?;
    ensure(data.len() <= limit, "Изменился размер файла.")?;
    Ok(data)
}

fn component(name: &str) -> Option<&'static str> {
    let s = name.to_ascii_lowercase();
    let core = s.strip_suffix(".dll")?;
    let base = core
        .strip_prefix("msvcp")
        .or_else(|| core.strip_prefix("vcruntime"))
        .or_else(|| core.strip_prefix("msvcr"))
        .or_else(|| core.strip_prefix("concrt"))
        .or_else(|| core.strip_prefix("vcomp"))?;
    Some(match base {
        "140" | "140_1" | "140_2" | "140_atomic_wait" | "140_codecvt_ids" => "vc14",
        "120" => "vc12",
        "110" => "vc11",
        "100" => "vc10",
        "90" => "vc9",
        "80" => "vc8",
        _ => return None,
    })
}

fn local_status(process: &str, file: &image::Image) -> &'static str {
    if !file.dll {
        return "wrong-file-type";
    }
    if !matches!(process, "x86" | "x64") || !matches!(file.arch, "x86" | "x64") {
        return "architecture-undetermined";
    }
    if process == file.arch {
        "same-architecture-unverified"
    } else {
        "different-architecture"
    }
}

fn inspect(inputs: &BTreeMap<String, Input>, preview: bool) -> Result<Value> {
    let mut images = BTreeMap::new();
    for (key, input) in inputs {
        if key.ends_with(".EXE") || key.ends_with(".DLL") {
            images.insert(key.clone(), image::inspect(&input.bytes)?);
        }
    }
    ensure(!images.is_empty(), "Не выбран ни один EXE или DLL.")?;
    let mut rows = Vec::new();
    let mut used = BTreeSet::new();
    let mut plans = Vec::new();
    for (key, pe) in &images {
        let mut facts = Facts::default();
        let input = &inputs[key];
        used.insert(key.clone());
        let mut imports = Vec::new();
        for (dll, when) in &pe.imports {
            let item = dll.to_uppercase();
            let status = images
                .get(&item)
                .map(|p| local_status(pe.arch, p))
                .unwrap_or("not-selected");
            imports.push(json!({"name":dll,"when":when,"local":status}));
            if let Some(family) = component(dll) {
                facts.add(
                    "visual-cpp",
                    family,
                    pe.arch,
                    None,
                    &format!("{when}/{dll}"),
                )?;
                facts.unknown.insert("minimum-vc-runtime-version");
            }
            if status == "different-architecture" {
                facts.unknown.insert("incompatible-local-dll");
            }
        }
        for (index, data) in pe.manifests.iter().enumerate() {
            declarations::xml(
                &mut facts,
                pe.arch,
                data,
                &format!("resource/manifest/{}", index + 1),
                true,
            )?;
        }
        let base = &key[..key.len() - 4];
        for (kind, name) in [
            ("manifest", format!("{key}.MANIFEST")),
            ("config", format!("{key}.CONFIG")),
            ("runtime", format!("{base}.RUNTIMECONFIG.JSON")),
        ] {
            let Some(decl) = inputs.get(&name) else {
                continue;
            };
            if kind == "runtime"
                && images.contains_key(&format!("{base}.EXE"))
                && key.ends_with(".DLL")
            {
                // In an apphost + assembly pair, the host chooses process bitness.
                facts
                    .unknown
                    .insert("runtime-declaration-recorded-on-apphost");
                continue;
            }
            used.insert(name);
            if kind == "runtime" {
                declarations::modern(&mut facts, pe.arch, &decl.bytes, &decl.name)?;
            } else {
                declarations::xml(
                    &mut facts,
                    pe.arch,
                    &decl.bytes,
                    &decl.name,
                    kind == "manifest",
                )?;
            }
        }
        let has = |family| facts.requirements.iter().any(|r| r.family == family);
        if has("dotnet-framework") && has("dotnet") {
            facts.unknown.insert("conflicting-runtime-declarations");
        }
        if pe.managed && !has("dotnet-framework") && !has("dotnet") {
            facts.unknown.insert("clr-family-and-version");
        }
        if !matches!(pe.arch, "x86" | "x64") {
            facts.unknown.insert("process-architecture");
        }
        facts.unknown.insert("runtime-only-library-requests");
        if preview {
            plans.push(catalog::assess(&input.name, pe.arch, &facts, &imports));
        }
        rows.push(json!({"file":input.name,"sha256":input.hash,"machine":pe.machine,"architecture":pe.arch,
            "managed":pe.managed,"dll":pe.dll,"imports":imports,"manifests":pe.manifests.len(),
            "requirements":facts.requirements,"unknown":facts.unknown}));
    }
    ensure(
        used.len() == inputs.len(),
        "Файл конфигурации не относится ни к одному выбранному PE.",
    )?;
    let inventory: Vec<_> = inputs
        .values()
        .map(|i| json!({"file":i.name,"size":i.bytes.len(),"sha256":i.hash}))
        .collect();
    if preview {
        return catalog::plan(&inventory, &rows, plans);
    }
    Ok(
        json!({"schema":1,"operation":"inspect-only","executed":false,"network":false,
       "inventory":inventory,"images":rows,"provider":null,"download_bytes":null,"install_allowed":false,
       "reason":"no-verified-component-catalog"}),
    )
}

fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(1);
    let flag = args.next().ok_or(HELP)?;
    #[cfg(feature = "qa-provider")]
    if flag == "qa" {
        return provider::dispatch(args.collect());
    }
    if flag == "--help" {
        println!("{HELP}");
        return Ok(());
    }
    let result = if flag == "verify" {
        let id = args.next().ok_or(HELP)?;
        let file = args.next().ok_or(HELP)?;
        ensure(args.next().is_none(), HELP)?;
        catalog::verify(id.to_str().ok_or(HELP)?, Path::new(&file))?
    } else {
        let preview = flag == "plan" || flag == "explain";
        ensure(
            flag == "--" || (preview && args.next().is_some_and(|v| v == "--")),
            HELP,
        )?;
        let inputs = read_inputs(&args.map(PathBuf::from).collect::<Vec<_>>())?;
        inspect(&inputs, preview)?
    };
    if flag == "explain" {
        print!("{}", explain::render(&result)?);
    } else {
        println!("{}", serde_json::to_string_pretty(&result)?);
    }
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("neko-component-plan: {e}");
            ExitCode::from(2)
        }
    }
}
