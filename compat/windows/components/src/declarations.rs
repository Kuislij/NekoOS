use crate::{Facts, MAX_CONFIG, Result, ensure};
use roxmltree::{Document, ParsingOptions};
use serde::Deserialize;

fn decode(bytes: &[u8]) -> Result<String> {
    ensure(
        !bytes.is_empty() && bytes.len() <= MAX_CONFIG,
        "Недопустимый размер файла настроек.",
    )?;
    let text = if bytes.starts_with(&[255, 254]) || bytes.starts_with(&[254, 255]) {
        ensure(bytes.len() % 2 == 0, "Неполный UTF-16.")?;
        let words = bytes[2..]
            .chunks_exact(2)
            .map(|p| {
                if bytes[0] == 255 {
                    u16::from_le_bytes([p[0], p[1]])
                } else {
                    u16::from_be_bytes([p[0], p[1]])
                }
            })
            .collect::<Vec<_>>();
        String::from_utf16(&words)?
    } else {
        std::str::from_utf8(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes))?.to_owned()
    };
    Ok(text.trim_end_matches('\0').to_owned())
}

fn numeric_version(v: &str) -> bool {
    let mut count = 0;
    for part in v.split('.') {
        if part.is_empty() || part.len() > 8 || !part.bytes().all(|n| n.is_ascii_digit()) {
            return false;
        }
        count += 1;
    }
    (2..=4).contains(&count)
}

fn assembly_arch<'a>(declared: Option<&str>, process: &'a str, facts: &mut Facts) -> &'a str {
    let target = match declared {
        Some("x86") => "x86",
        Some("amd64") => "x64",
        Some("*") | None => return process,
        _ => {
            facts.unknown.insert("assembly-architecture");
            return "unspecified";
        }
    };
    if matches!(process, "x86" | "x64") && target != process {
        facts.unknown.insert("assembly-architecture-conflict");
    }
    target
}

pub fn xml(facts: &mut Facts, arch: &str, data: &[u8], source: &str, manifest: bool) -> Result<()> {
    let text = decode(data)?;
    let doc = Document::parse_with_options(
        &text,
        ParsingOptions {
            allow_dtd: false,
            nodes_limit: 4096,
            ..Default::default()
        },
    )?;
    let root = doc.root_element();
    let tag = root.tag_name();
    if manifest {
        ensure(
            tag.name() == "assembly" && tag.namespace() == Some("urn:schemas-microsoft-com:asm.v1"),
            "Неизвестный формат манифеста сборки.",
        )?;
        for dep in root
            .children()
            .filter(|n| n.has_tag_name(("urn:schemas-microsoft-com:asm.v1", "dependency")))
        {
            for group in dep.children().filter(|n| {
                n.has_tag_name(("urn:schemas-microsoft-com:asm.v1", "dependentAssembly"))
            }) {
                for node in group.children().filter(|n| {
                    n.has_tag_name(("urn:schemas-microsoft-com:asm.v1", "assemblyIdentity"))
                }) {
                    let component = node.attribute("name").ok_or("Сборка без имени.")?;
                    let target =
                        assembly_arch(node.attribute("processorArchitecture"), arch, facts);
                    let version = node.attribute("version");
                    ensure(
                        version.is_none_or(numeric_version),
                        "Неверная версия зависимой сборки.",
                    )?;
                    let family =
                        if component.starts_with("Microsoft.VC") && component.ends_with(".CRT") {
                            "visual-cpp-sxs"
                        } else {
                            "side-by-side"
                        };
                    facts.add(family, component, target, version, source)?;
                }
            }
        }
    } else {
        ensure(
            tag.name() == "configuration" && tag.namespace().is_none(),
            "Нужен файл configuration.",
        )?;
        for startup in root.children().filter(|n| n.has_tag_name("startup")) {
            for node in startup
                .children()
                .filter(|n| n.has_tag_name("supportedRuntime"))
            {
                let clr = node.attribute("version").ok_or("Нет версии CLR.")?;
                ensure(
                    clr.strip_prefix('v').is_some_and(numeric_version),
                    "Неверная версия CLR.",
                )?;
                facts.add("clr", "CLR", arch, Some(clr), source)?;
                if let Some(sku) = node.attribute("sku") {
                    let version = sku
                        .strip_prefix(".NETFramework,Version=v")
                        .and_then(|v| v.split(',').next());
                    ensure(
                        version.is_some_and(numeric_version),
                        "Неизвестная версия .NET Framework.",
                    )?;
                    facts.add("dotnet-framework", ".NET Framework", arch, version, source)?;
                } else {
                    facts.unknown.insert("exact-dotnet-framework-target");
                }
            }
        }
    }
    Ok(())
}

#[derive(Deserialize)]
struct RuntimeFile {
    #[serde(rename = "runtimeOptions")]
    options: Options,
}

#[derive(Deserialize)]
struct Options {
    framework: Option<Framework>,
    #[serde(default)]
    frameworks: Vec<Framework>,
    #[serde(default, rename = "includedFrameworks")]
    included: Vec<Framework>,
    #[serde(default, rename = "rollForward")]
    roll_forward: Option<String>,
    #[serde(default, rename = "rollForwardOnNoCandidateFx")]
    legacy_policy: Option<i32>,
    #[serde(default, rename = "applyPatches")]
    patches: Option<bool>,
}

#[derive(Deserialize)]
struct Framework {
    name: String,
    version: String,
    #[serde(default, rename = "rollForward")]
    roll_forward: Option<String>,
    #[serde(default, rename = "applyPatches")]
    patches: Option<bool>,
}

pub fn modern(facts: &mut Facts, arch: &str, bytes: &[u8], source: &str) -> Result<()> {
    ensure(
        bytes.len() <= MAX_CONFIG,
        "Слишком большой файл параметров .NET.",
    )?;
    let RuntimeFile { options: opt } =
        serde_json::from_slice(bytes.strip_prefix(b"\xef\xbb\xbf").unwrap_or(bytes))?;
    ensure(
        opt.framework.is_none() || opt.frameworks.is_empty(),
        "Неоднозначный список .NET.",
    )?;
    let external = opt.framework.is_some() || !opt.frameworks.is_empty();
    if opt.roll_forward.is_some() || opt.legacy_policy.is_some() || opt.patches.is_some() {
        facts.unknown.insert("explicit-runtime-policy");
    }
    ensure(
        !external || opt.included.is_empty(),
        "Конфликт объявлений .NET.",
    )?;
    if !external && opt.included.is_empty() {
        facts.unknown.insert("dotnet-runtime-selection");
    }
    for fw in opt
        .framework
        .into_iter()
        .chain(opt.frameworks)
        .chain(opt.included)
    {
        if fw.roll_forward.is_some() || fw.patches.is_some() {
            facts.unknown.insert("explicit-runtime-policy");
        }
        ensure(
            numeric_version(&fw.version),
            "Неподдерживаемое обозначение версии .NET.",
        )?;
        facts.add(
            if external {
                "dotnet"
            } else {
                "dotnet-included"
            },
            &fw.name,
            arch,
            Some(&fw.version),
            source,
        )?;
    }
    // A runtimeconfig requests a family and version. Selection and roll-forward
    // policy require a real compatible host and cannot be inferred here.
    facts.unknown.insert("effective-dotnet-runtime-version");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn clr_version_does_not_determine_framework() -> Result<()> {
        let config = r#"<configuration><startup><supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8"/></startup></configuration>"#;
        let mut f = Facts::default();
        xml(&mut f, "anycpu", config.as_bytes(), "a.exe.config", false)?;
        assert!(f.requirements.iter().any(
            |r| r.family == "dotnet-framework" && r.requested_version.as_deref() == Some("4.8")
        ));
        let mut other = Facts::default();
        let data = config.replace(" sku=\".NETFramework,Version=v4.8\"", "");
        let wide: Vec<_> = [0xff, 0xfe]
            .into_iter()
            .chain(data.encode_utf16().flat_map(u16::to_le_bytes))
            .collect();
        xml(&mut other, "x86", &wide, "b.exe.config", false)?;
        assert_eq!(other.requirements.len(), 1);
        assert!(other.unknown.contains("exact-dotnet-framework-target"));
        Ok(())
    }
    #[test]
    fn modern_runtime_and_included_files_are_distinct() -> Result<()> {
        let mut f = Facts::default();
        let input = r#"{"runtimeOptions":{"frameworks":[{"name":"Microsoft.NETCore.App","version":"8.0.0"},{"name":"Microsoft.WindowsDesktop.App","version":"8.0.2"}]}}"#;
        modern(&mut f, "x64", input.as_bytes(), "a.runtimeconfig.json")?;
        assert_eq!(f.requirements.len(), 2);
        assert!(
            f.requirements
                .iter()
                .all(|r| r.family == "dotnet" && r.architecture == "x64")
        );
        let mut included = Facts::default();
        modern(
            &mut included,
            "x86",
            input.replace("frameworks", "includedFrameworks").as_bytes(),
            "a.runtimeconfig.json",
        )?;
        assert!(
            included
                .requirements
                .iter()
                .all(|r| r.family == "dotnet-included")
        );
        assert!(
            modern(
                &mut included,
                "x86",
                br#"{"runtimeOptions":{},"runtimeOptions":{}}"#,
                "bad"
            )
            .is_err()
        );
        assert!(
            modern(
                &mut included,
                "x86",
                input.replace("8.0.0", "latest").as_bytes(),
                "bad"
            )
            .is_err()
        );
        Ok(())
    }
    #[test]
    fn dependency_not_the_program_identity() -> Result<()> {
        let text = r#"<assembly xmlns="urn:schemas-microsoft-com:asm.v1"><assemblyIdentity name="ThisProgram"/>
            <dependency><dependentAssembly><assemblyIdentity name="Microsoft.VC90.CRT"
            version="9.0.30729.1" processorArchitecture="x86"/></dependentAssembly></dependency></assembly>"#;
        let mut f = Facts::default();
        xml(&mut f, "x64", text.as_bytes(), "sample", true)?;
        assert_eq!(f.requirements.len(), 1);
        assert_eq!(
            f.requirements.first().unwrap().component,
            "Microsoft.VC90.CRT"
        );
        assert!(f.unknown.contains("assembly-architecture-conflict"));
        assert!(
            xml(
                &mut f,
                "x64",
                b"<!DOCTYPE configuration [<!ENTITY x 'test'>]><configuration>&x;</configuration>",
                "bad",
                false
            )
            .is_err()
        );
        Ok(())
    }
}
