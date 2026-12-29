//! Edit only our desktop ID. Old defaults stay in the XDG preference list,
//! including when the component is temporarily absent after a rollback.
use std::collections::{BTreeMap, BTreeSet};

pub const ID: &str = "org.nekoos.Windows.desktop";
const EXE: &str = "application/vnd.microsoft.portable-executable";
const DOWNLOAD: &str = "application/x-msdownload";
const MSI: &str = "application/x-msi";
const GROUPS: [&str; 2] = ["[Default Applications]", "[Added Associations]"];
const CREATED: &str = "# NekoOS Windows handler group";

pub fn types(scope: &str) -> Result<&'static [&'static str], &'static str> {
    match scope {
        "exe" => Ok(&[EXE, DOWNLOAD]),
        "msi" => Ok(&[MSI]),
        "both" => Ok(&[EXE, DOWNLOAD, MSI]),
        _ => Err("Выберите exe, msi или both."),
    }
}

fn canonical(key: &str) -> &str {
    match key {
        "application/x-ms-dos-executable" => DOWNLOAD,
        _ => key,
    }
}

fn values(old: &str, enable: bool) -> Result<String, &'static str> {
    let ids = old.split_inclusive(';').collect::<Vec<_>>();
    let ours = |s: &str| s.trim_end_matches(';').trim() == ID;
    if enable && (old.trim().is_empty() || old.contains('\\')) {
        return Err("Неоднозначная запись в mimeapps.list. Проверьте её в настройках Xfce.");
    }
    if enable && ids.first().is_some_and(|s| ours(s)) {
        return Ok(old.into());
    }
    let mut result = if enable {
        format!("{ID};")
    } else {
        String::new()
    };
    for token in ids {
        if !ours(token) {
            result.push_str(token);
        }
    }
    Ok(result)
}

/// A per-key merge is essential. Restoring a historical copy of the user's
/// file would undo later choices for other file types or another application.
pub fn edit(input: &str, kinds: &[&str], enable: bool) -> Result<String, &'static str> {
    if input.contains('\0') || input.starts_with('\u{feff}') {
        return Err("Неизвестный формат mimeapps.list.");
    }
    let newline = if input.contains("\r\n") { "\r\n" } else { "\n" };
    let mut lines: Vec<String> = input.split_inclusive('\n').map(String::from).collect();
    let mut sections = BTreeMap::new();
    let mut found = BTreeSet::new();
    let mut touched = BTreeSet::new();
    let mut current = None;
    for (index, line) in lines.iter_mut().enumerate() {
        let raw = line.trim();
        if raw.starts_with('[') {
            if !raw.ends_with(']') {
                return Err("Незакрытая секция mimeapps.list.");
            }
            current = GROUPS.iter().position(|g| *g == raw);
            if let Some(group) = current
                && sections.insert(group, index).is_some()
            {
                return Err("Повторная секция mimeapps.list.");
            }
            continue;
        }
        let Some(group) = current else { continue };
        if raw.starts_with('#') || raw.is_empty() {
            continue;
        }
        let Some((key, rest)) = line.split_once('=') else {
            return Err("Некорректная запись mimeapps.list.");
        };
        let Some(kind) = kinds.iter().position(|&n| canonical(key.trim()) == n) else {
            continue;
        };
        if !found.insert((group, kind)) {
            return Err("В mimeapps.list несколько правил для одного типа.");
        }
        let old = rest.trim_end_matches(['\r', '\n']);
        let changed = values(old, enable)?;
        if changed != old {
            touched.insert(group);
            *line = if changed.trim().is_empty() {
                String::new()
            } else {
                format!("{key}={changed}{}", &rest[old.len()..])
            };
        }
    }
    for (group, header) in GROUPS.iter().enumerate() {
        if enable {
            let mut rows = String::new();
            for (kind, name) in kinds.iter().enumerate() {
                if !found.contains(&(group, kind)) {
                    rows.push_str(&format!("{name}={ID};{newline}"));
                }
            }
            if rows.is_empty() {
                continue;
            }
            if let Some(&index) = sections.get(&group) {
                if !lines[index].ends_with('\n') {
                    lines[index].push_str(newline);
                }
                lines[index].push_str(&rows);
            } else {
                lines.push(format!("{header}{newline}{CREATED}{newline}{rows}"));
            }
        } else if touched.contains(&group)
            && let Some(&index) = sections.get(&group)
        {
            let entries = lines[index + 1..]
                .iter()
                .take_while(|line| !line.trim().starts_with('['));
            let mut content = entries.filter(|s| !s.is_empty());
            if content
                .next()
                .is_some_and(|line| line.trim_end() == CREATED)
                && content.all(|line| line.trim().is_empty() || line.trim().starts_with('#'))
            {
                lines[index].clear();
                if let Some(mark) = lines[index + 1..].iter_mut().find(|line| !line.is_empty()) {
                    mark.clear();
                }
            }
        }
    }
    // Put new sections before the original text so even a missing final
    // newline in an unrelated setting is preserved byte for byte.
    let original_count = input.split_inclusive('\n').count();
    let new = lines.split_off(original_count);
    Ok(new.concat() + &lines.concat())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_roundtrip_for_common_files_and_incremental_choices() {
        for original in [
            "",
            "[Other]\nkey=value",
            "# comment\r\n[Default Applications]\r\napplication/x-msi =old.desktop;other.desktop;\r\n",
            "[Added Associations]\ntext/plain=keep.desktop;\n[Default Applications]\napplication/x-ms-dos-executable=a.desktop\n",
        ] {
            let exe = edit(original, types("exe").unwrap(), true).unwrap();
            assert!(!exe.contains(&format!("{MSI}={ID}")));
            let both = edit(&exe, types("msi").unwrap(), true).unwrap();
            assert_eq!(edit(&both, types("both").unwrap(), true).unwrap(), both);
            assert_eq!(
                edit(&both, types("exe").unwrap(), false)
                    .unwrap()
                    .matches(ID)
                    .count(),
                2
            );
            assert_eq!(
                edit(&both, types("both").unwrap(), false).unwrap(),
                original
            );
        }
    }

    #[test]
    fn later_user_preference_and_unrelated_records_win() {
        let file = format!(
            "[Default Applications]\n{EXE}=new.desktop;{ID};other.desktop;\n{MSI}=third.desktop\ntext/plain={ID};\n"
        );
        let target = edit(&file, types("both").unwrap(), false).unwrap();
        assert_eq!(target, file.replacen(&format!(";{ID};"), ";", 1));
        assert_eq!(
            edit(&target, types("both").unwrap(), false).unwrap(),
            target
        );
    }

    #[test]
    fn fail_closed_on_ambiguous_defaults() {
        for file in [
            "[Default Applications]\n[Default Applications]\n",
            "[Default Applications]\napplication/x-msdownload=one\napplication/x-ms-dos-executable=two\n",
            "[Added Associations]\napplication/x-msi=\n",
            "[Default Applications]\ntext/plain=\0",
        ] {
            assert!(edit(file, types("both").unwrap(), true).is_err());
        }
        assert!(types("all").is_err());
    }
}
