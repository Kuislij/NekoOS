//! Offline review only. Package names, origins and hashes come from the
//! reviewed build, never from an application, a local plan or a URL argument.
use super::{Facts, Result, component, ensure, stamp};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256, Sha512};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::OpenOptions;
use std::io::Read;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::Path;

const CATALOG: &[u8] = include_bytes!("../runtime-sources.json");

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Catalog {
    schema: u32,
    reviewed: String,
    origins: BTreeMap<String, Value>,
    packages: BTreeMap<String, Package>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Package {
    origin: String,
    version: String,
    architecture: String,
    url: String,
    bytes: u64,
    installed_bytes: Option<u64>,
    algorithm: String,
    digest: String,
    terms: String,
    information: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    manifest: Option<String>,
    requires: Vec<String>,
}

impl Package {
    // Keep an accidental copy of another architecture's row from passing
    // validation even if its hash, length and origin are all consistent.
    fn identity_matches(&self, id: &str, relative: &str) -> bool {
        let version = &self.version;
        let arch = &self.architecture;
        match self.origin.as_str() {
            "arch" => {
                let (machine, expected): (&str, &[&str]) = match id {
                    "ntsync-autoload" => ("any", &[]),
                    "wine" => ("x86_64", &["ntsync-autoload"]),
                    "wine-mono" => ("x86_64", &["wine"]),
                    _ => return false,
                };
                arch == machine
                    && relative == format!("{id}-{version}-{arch}.pkg.tar.zst")
                    && self.requires == expected
                    && self.installed_bytes.is_some_and(|n| n > 0)
                    && self.manifest.is_none()
            }
            "vc" | "dotnet"
                if matches!(arch.as_str(), "x64" | "x86") && self.requires.is_empty() =>
            {
                if self.origin == "vc" {
                    let mut parts = relative.split('/');
                    return id == format!("vc14-{arch}")
                        && version.starts_with("14.")
                        && parts.next().is_some()
                        && parts.next().is_some_and(|v| v.eq_ignore_ascii_case(&self.digest))
                        && parts.next() == Some(format!("VC_redist.{arch}.exe").as_str())
                        && parts.next().is_none()
                        && self.manifest.as_ref().is_some_and(|url| {
                            url.starts_with("https://github.com/microsoft/winget-pkgs/blob/")
                                && url.ends_with(&format!(
                                    "/{arch}/{version}/Microsoft.VCRedist.2015%2B.{arch}.installer.yaml"
                                ))
                        });
                }
                version == "10.0.16"
                    && self.manifest.is_none()
                    && ((id == format!("net10-core-{arch}")
                        && relative
                            == format!(
                                "Runtime/{version}/dotnet-runtime-{version}-win-{arch}.exe"
                            ))
                        || (id == format!("net10-desktop-{arch}")
                            && relative
                                == format!(
                                    "WindowsDesktop/{version}/windowsdesktop-runtime-{version}-win-{arch}.exe"
                                )))
            }
            _ => false,
        }
    }
}

fn validate(catalog: &Catalog) -> Result<()> {
    ensure(catalog.schema == 1, "Неизвестный формат каталога.")?;
    for (id, p) in &catalog.packages {
        let (prefix, algorithm, length) = match p.origin.as_str() {
            "arch" => (
                "https://archive.archlinux.org/repos/2026/09/29/extra/os/x86_64/",
                "sha256",
                64,
            ),
            "dotnet" => ("https://builds.dotnet.microsoft.com/dotnet/", "sha512", 128),
            "vc" => (
                "https://download.visualstudio.microsoft.com/download/pr/",
                "sha256",
                64,
            ),
            _ => return Err("Неизвестный источник.".into()),
        };
        ensure(
            catalog.origins.contains_key(&p.origin)
                && p.url.starts_with(prefix)
                && p.identity_matches(id, &p.url[prefix.len()..])
                && p.url[prefix.len()..].split('/').all(|part| {
                    !matches!(part, "" | "." | "..")
                        && part
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b"-_.".contains(&b))
                })
                && p.algorithm == algorithm
                && p.digest.len() == length
                && p.digest
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                && (1..=256 * 1024 * 1024).contains(&p.bytes)
                && !p.terms.is_empty()
                && p.requires
                    .iter()
                    .all(|name| name != id && catalog.packages.contains_key(name)),
            "Не удалось проверить запись в каталоге.",
        )?;
    }
    Ok(())
}

fn read() -> Result<Catalog> {
    let catalog: Catalog = serde_json::from_slice(CATALOG)?;
    validate(&catalog)?;
    Ok(catalog)
}

#[derive(Serialize)]
pub struct Advice<'a> {
    file: &'a str,
    process: &'a str,
    // These are alternatives for the same family. They must never be
    // flattened into one installation transaction.
    alternatives: BTreeMap<&'static str, Vec<String>>,
    review: BTreeSet<&'static str>,
}

fn add_vc(plan: &mut Advice, imports: &[Value]) {
    let arch = plan.process;
    if !matches!(arch, "x86" | "x64") {
        plan.review.insert("unknown-vc-process");
        return;
    }
    let vc: Vec<_> = imports
        .iter()
        .filter_map(|row| {
            let name = row["name"].as_str()?;
            (component(name) == Some("vc14")).then_some((name, &row["local"]))
        })
        .collect();
    if vc.is_empty() || vc.iter().any(|(_, state)| *state != "not-selected") {
        plan.review.insert("check-local-vc-first");
        return;
    }
    // Confirmed names in the exact Arch Wine payload. This says nothing
    // about the implementation of an individual function.
    let supported = vc
        .iter()
        .all(|(name, _)| match name.to_ascii_lowercase().as_str() {
            "vcruntime140.dll"
            | "msvcp140.dll"
            | "msvcp140_1.dll"
            | "msvcp140_2.dll"
            | "msvcp140_atomic_wait.dll"
            | "msvcp140_codecvt_ids.dll" => true,
            "vcruntime140_1.dll" => arch == "x64",
            _ => false,
        });
    let mut options = Vec::new();
    if supported {
        options.push("wine".into());
        plan.review.insert("confirm-wine-api-at-runtime");
    }
    options.push(format!("vc14-{arch}"));
    plan.alternatives.insert("vc14", options);
    plan.review.insert("minimum-vc-runtime-version");
    plan.review.insert("vc-archived-copy-only");
}

fn add_modern(plan: &mut Advice, facts: &Facts) {
    let mut desktop = false;
    let mut families = BTreeSet::new();
    for req in facts.requirements.iter().filter(|r| r.family == "dotnet") {
        match req.component.as_str() {
            "Microsoft.NETCore.App" => (),
            "Microsoft.WindowsDesktop.App" => desktop = true,
            _ => {
                plan.review.insert("unreviewed-dotnet-family");
                return;
            }
        }
        let version = req.requested_version.as_deref().unwrap_or("");
        if version.starts_with("8.0.") || version.starts_with("9.0.") {
            plan.review.insert("dotnet-line-out-of-support");
            return;
        }
        let patch = version
            .strip_prefix("10.0.")
            .and_then(|v| v.parse::<u32>().ok());
        if !patch.is_some_and(|n| n <= 16 && version == format!("10.0.{n}"))
            || !families.insert(req.component.as_str())
        {
            plan.review.insert("unreviewed-dotnet-version");
            return;
        }
    }
    if facts.unknown.contains("explicit-runtime-policy") {
        plan.review.insert("explicit-runtime-policy");
    } else if !matches!(plan.process, "x86" | "x64") {
        plan.review.insert("unknown-dotnet-process");
    } else {
        let kind = if desktop { "desktop" } else { "core" };
        plan.alternatives
            .insert("dotnet", vec![format!("net10-{kind}-{}", plan.process)]);
        plan.review.insert("confirm-dotnet-host-resolution");
    }
}

pub fn assess<'a>(file: &'a str, arch: &'a str, facts: &Facts, imports: &[Value]) -> Advice<'a> {
    let mut plan = Advice {
        file,
        process: arch,
        alternatives: BTreeMap::new(),
        review: BTreeSet::new(),
    };
    let has = |name| facts.requirements.iter().any(|r| r.family == name);
    if facts.unknown.contains("incompatible-local-dll") {
        plan.review.insert("incompatible-local-dll");
        return plan;
    }
    if has("visual-cpp") {
        if facts
            .requirements
            .iter()
            .any(|r| r.family == "visual-cpp" && r.component != "vc14")
        {
            plan.review.insert("unreviewed-vc-family");
        } else {
            add_vc(&mut plan, imports);
        }
    }
    if has("visual-cpp-sxs") {
        plan.review.insert("review-sxs-identity");
    }
    if has("dotnet") && has("dotnet-framework") {
        plan.review.insert("conflicting-runtime-declarations");
    } else if has("dotnet-included") {
        plan.review.insert("runtime-bundled-with-application");
    } else if has("dotnet") {
        add_modern(&mut plan, facts);
    } else if has("dotnet-framework") {
        let targets: Vec<_> = facts
            .requirements
            .iter()
            .filter(|r| r.family == "dotnet-framework")
            .map(|r| r.requested_version.as_deref())
            .collect();
        if targets == [Some("4.8")] && matches!(arch, "x86" | "x64" | "anycpu") {
            plan.alternatives
                .insert("framework", vec!["wine-mono".into()]);
            plan.review.insert("confirm-mono-behaviour");
            if arch == "anycpu" {
                plan.review.insert("confirm-actual-process-architecture");
            }
        } else {
            plan.review.insert("unreviewed-framework-version");
        }
    } else if has("clr") || facts.unknown.contains("clr-family-and-version") {
        plan.review.insert("need-runtime-declaration");
    }
    if plan.alternatives.is_empty() && plan.review.is_empty() {
        plan.review.insert("no-static-runtime-candidate");
    }
    plan
}

pub fn plan(inventory: &[Value], images: &[Value], advice: Vec<Advice>) -> Result<Value> {
    let catalog = read()?;
    let mut selected = BTreeMap::new();
    let mut sources = BTreeMap::new();
    let mut totals = BTreeMap::new();
    for candidate in advice
        .iter()
        .flat_map(|item| item.alternatives.values().flatten())
    {
        if totals.contains_key(candidate) {
            continue;
        }
        let mut pending = vec![candidate];
        let mut members = BTreeSet::new();
        let mut bytes = 0u64;
        while let Some(id) = pending.pop() {
            if !members.insert(id) {
                continue;
            }
            let pkg = catalog
                .packages
                .get(id)
                .ok_or("Нет проверенного поставщика.")?;
            pending.extend(&pkg.requires);
            sources.insert(&pkg.origin, &catalog.origins[&pkg.origin]);
            selected.insert(id, pkg);
            bytes = bytes
                .checked_add(pkg.bytes)
                .ok_or("Слишком большой объём.")?;
        }
        totals.insert(candidate, json!({"files":members, "bytes":bytes}));
    }
    Ok(json!({
        "schema":1,"operation":"review-only","network":false,"executed":false,"install_allowed":false,
        "download_allowed":false,"selected":null,"download_bytes":null,
        "catalog_sha256":format!("{:x}", Sha256::digest(CATALOG)),"reviewed":catalog.reviewed,
        "inventory":inventory,"images":images,"plans":advice,"packages":selected,"origins":sources,
        "consent":["Выбрать вариант и сверить версию с требованиями программы.",
            "Проверить условия издателя и отдельно подтвердить получение каждого пакета.",
            "Согласование загрузки не разрешает установку или доступ к документам."],
        "alternatives_on_qa_base":totals,
        "notice":"Размеры по вариантам для тестовой сборки без кэша. Общие файлы могут повторяться. Имена DLL не подтверждают совместимость."
    }))
}

/// A result describes only the bytes read from this descriptor. It is not
/// an installation token and must never authorize reopening a path later.
fn verify_file(pkg: &Package, path: &Path) -> Result<()> {
    let before = path.symlink_metadata()?;
    ensure(
        before.is_file() && before.nlink() == 1 && before.len() == pkg.bytes,
        "Нужен обычный файл указанного размера без ссылок.",
    )?;
    let initial = stamp(before);
    let handle = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK | libc::O_NOCTTY)
        .open(path)?;
    ensure(
        stamp(handle.metadata()?) == initial,
        "Файл заменён перед чтением.",
    )?;
    fn checksum<D: Digest>(mut reader: impl Read, mut d: D) -> Result<String> {
        let mut buffer = [0; 65536];
        loop {
            let count = reader.read(&mut buffer)?;
            if count == 0 {
                break;
            }
            d.update(&buffer[..count]);
        }
        Ok(d.finalize().iter().map(|b| format!("{b:02x}")).collect())
    }
    let limited = (&handle).take(pkg.bytes + 1);
    let value = match pkg.algorithm.as_str() {
        "sha256" => checksum(limited, Sha256::new())?,
        "sha512" => checksum(limited, Sha512::new())?,
        _ => return Err("Неизвестный алгоритм.".into()),
    };
    ensure(
        stamp(handle.metadata()?) == initial && stamp(path.symlink_metadata()?) == initial,
        "Архив изменился во время проверки.",
    )?;
    ensure(
        value == pkg.digest,
        "Файл не совпадает с записью доверенного каталога.",
    )
}

pub fn verify(id: &str, path: &Path) -> Result<Value> {
    let catalog = read()?;
    let package = catalog
        .packages
        .get(id)
        .ok_or("Нет такого пакета в каталоге.")?;
    verify_file(package, path)?;
    Ok(json!({
        "schema":1,"operation":"verify-only","network":false,"executed":false,"install_allowed":false,
        "catalog_sha256":format!("{:x}", Sha256::digest(CATALOG)),"reviewed":catalog.reviewed,
        "id":id,"package":package,"origin":catalog.origins[&package.origin],"matches_catalog":true,
        "checked_installer_signature":false,
        "notice":"Проверены размер и хеш файла по встроенному каталогу. Для установки нужна отдельная проверка издателя и согласие."
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::declarations;
    use std::fs;
    use std::os::unix::fs::{DirBuilderExt, symlink};

    #[test]
    fn reject_swapped_artifacts_and_unexpected_dependency_edges() -> Result<()> {
        for (one, other) in [
            ("vc14-x64", "vc14-x86"),
            ("net10-desktop-x64", "net10-core-x64"),
            ("net10-core-x86", "net10-core-x64"),
            ("wine", "wine-mono"),
        ] {
            let mut catalog = read()?;
            let item = catalog.packages.remove(other).unwrap();
            catalog.packages.insert(one.into(), item);
            assert!(validate(&catalog).is_err());
        }
        let mut catalog = read()?;
        catalog
            .packages
            .get_mut("wine")
            .unwrap()
            .requires
            .push("wine-mono".into());
        assert!(validate(&catalog).is_err());
        Ok(())
    }

    #[test]
    fn exact_process_and_import_gate_provider_choices() -> Result<()> {
        for arch in ["x86", "x64"] {
            let mut facts = Facts::default();
            facts.add("visual-cpp", "vc14", arch, None, "load/vcruntime140.dll")?;
            let imp = json!({"name":"VCRUNTIME140.dll","local":"not-selected"});
            let a = assess("file.exe", arch, &facts, &[imp]);
            assert_eq!(
                a.alternatives["vc14"],
                ["wine".to_string(), format!("vc14-{arch}")]
            );
            assert!(a.review.contains("minimum-vc-runtime-version"));
            let local = json!({"name":"VCRUNTIME140.dll","local":"compatible"});
            assert!(
                assess("file.exe", arch, &facts, &[local])
                    .alternatives
                    .is_empty()
            );
            facts.unknown.insert("incompatible-local-dll");
            assert!(
                assess("file.exe", arch, &facts, &[])
                    .alternatives
                    .is_empty()
            );
        }
        Ok(())
    }

    fn runtime(arch: &str, body: &str) -> Result<Value> {
        let mut f = Facts::default();
        declarations::modern(&mut f, arch, body.as_bytes(), "App.runtimeconfig.json")?;
        plan(&[], &[], vec![assess("App.dll", arch, &f, &[])])
    }

    #[test]
    fn desktop_includes_core_once_and_installer_is_not_an_authorization() -> Result<()> {
        for arch in ["x86", "x64"] {
            let config = r#"{"runtimeOptions":{"frameworks":[{"name":"Microsoft.NETCore.App","version":"10.0.0"},{"name":"Microsoft.WindowsDesktop.App","version":"10.0.16"}]}}"#;
            let resolved = runtime(arch, config)?;
            let id = format!("net10-desktop-{arch}");
            assert_eq!(resolved["packages"].as_object().unwrap().len(), 1);
            assert_eq!(resolved["packages"][&id]["architecture"], arch);
            assert_eq!(resolved["packages"][&id]["algorithm"], "sha512");
            assert!(resolved["packages"][&id]["bytes"].as_u64().unwrap() > 50_000_000);
            for flag in ["network", "executed", "install_allowed", "download_allowed"] {
                assert_eq!(resolved[flag], false);
            }
            assert!(resolved["selected"].is_null());
        }
        Ok(())
    }

    #[test]
    fn never_guess_a_framework_architecture_or_override_a_pin() -> Result<()> {
        let core = r#"{"runtimeOptions":{"framework":{"name":"Microsoft.NETCore.App","version":"10.0.0"}}}"#;
        assert!(runtime("x86", core)?["packages"]["net10-core-x86"].is_object());
        for body in [
            core.replace("10.0.0", "10.0.17"),
            core.replace("10.0.0", "8.0.0"),
            core.replace("10.0.0", "10.0.0.1"),
            core.replace("10.0.0", "10.0.001"),
            core.replace("Microsoft.NETCore.App", "Unreviewed.Framework"),
            core.replace("\"framework\":", "\"applyPatches\":false,\"framework\":"),
            core.replace(
                "\"framework\":",
                "\"rollForward\":\"Disable\",\"framework\":",
            ),
            core.replace("\"name\":", "\"rollForward\":\"Disable\",\"name\":"),
            core.replace("\"framework\":{", "\"includedFrameworks\":[{")
                .replace("}}}", "}]}}"),
        ] {
            assert_eq!(runtime("x64", &body)?["packages"], json!({}), "{body}");
        }
        assert_eq!(runtime("anycpu", core)?["packages"], json!({}));
        let mut f = Facts::default();
        f.add(
            "dotnet-framework",
            ".NET Framework",
            "anycpu",
            Some("4.8"),
            "file.config",
        )?;
        let mono = plan(&[], &[], vec![assess("Classic.exe", "anycpu", &f, &[])])?;
        assert_eq!(mono["packages"]["wine-mono"]["requires"], json!(["wine"]));
        assert_eq!(mono["packages"]["wine"]["origin"], "arch");
        f.add(
            "dotnet",
            "Microsoft.NETCore.App",
            "x64",
            Some("10.0.0"),
            "runtimeconfig.json",
        )?;
        assert!(
            assess("Classic.exe", "x64", &f, &[])
                .alternatives
                .is_empty()
        );
        Ok(())
    }

    #[test]
    fn local_review_rejects_same_length_corruption_substitution_and_links() -> Result<()> {
        let path = std::env::temp_dir().join(format!("neko-review-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&path)?;
        let file = path.join("sample");
        let alias = path.join("link");
        let mut pkg = read()?.packages.remove("wine").unwrap();
        let data = b"neko test file";
        pkg.bytes = data.len() as u64;
        pkg.digest = format!("{:x}", Sha256::digest(data));
        fs::write(&file, data)?;
        verify_file(&pkg, &file)?;
        pkg.algorithm = "sha512".into();
        assert!(verify_file(&pkg, &file).is_err());
        pkg.digest = format!("{:x}", Sha512::digest(data));
        verify_file(&pkg, &file)?;
        symlink(&file, &alias)?;
        assert!(verify_file(&pkg, &alias).is_err());
        fs::remove_file(&alias)?;
        fs::hard_link(&file, &alias)?;
        assert!(verify_file(&pkg, &file).is_err());
        fs::remove_file(&alias)?;
        fs::write(&file, b"neko test File")?;
        assert!(verify_file(&pkg, &file).is_err());
        assert!(verify("wine", &file).is_err());
        assert!(verify("https://example.invalid/file", &file).is_err());
        fs::remove_file(file)?;
        fs::remove_dir(path)?;
        Ok(())
    }
}
