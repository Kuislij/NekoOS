//! Encode one Win32 command line for a CRT-style parser. Never invoke cmd.exe.
use std::path::Path;

pub fn windows_path(path: &Path) -> Result<String, String> {
    let path = path.to_str().ok_or("Путь должен быть в UTF-8.")?;
    if !path.starts_with('/')
        || path.contains(['\\', ':', '*', '?', '"', '<', '>', '|', '\0'])
        || path
            .split('/')
            .any(|p| p.ends_with([' ', '.']) || p.chars().any(char::is_control))
    {
        return Err("Неоднозначный путь для диска Z.".into());
    }
    Ok(format!("Z:{}", path.replace('/', "\\")))
}

fn quote(value: &str, into: &mut String) {
    into.push('"');
    let mut backslashes = 0;
    for ch in value.chars() {
        if ch == '\\' {
            backslashes += 1;
            continue;
        }
        let count = if ch == '"' {
            2 * backslashes + 1
        } else {
            backslashes
        };
        into.extend(std::iter::repeat_n('\\', count));
        backslashes = 0;
        into.push(ch);
    }
    into.extend(std::iter::repeat_n('\\', backslashes * 2));
    into.push('"');
}

pub fn request(exe: &str, args: &[String]) -> Result<Vec<u8>, String> {
    if exe.is_empty() || exe.contains(['\0', '"']) || args.iter().any(|a| a.contains('\0')) {
        return Err("Некорректный аргумент программы.".into());
    }
    let mut line = String::new();
    quote(exe, &mut line);
    for arg in args {
        line.push(' ');
        // WinMain sees the unparsed tail. Quoting a simple switch changes
        // that string even though a console CRT would produce the same argv.
        if arg.is_empty() || arg.contains([' ', '\t', '\n', '\r', '"']) {
            quote(arg, &mut line);
        } else {
            line.push_str(arg);
        }
    }
    if line.encode_utf16().count() >= 32767 {
        return Err("Слишком длинная командная строка Windows.".into());
    }
    Ok(format!("{exe}\0{line}\0")
        .encode_utf16()
        .flat_map(u16::to_le_bytes)
        .collect())
}

#[derive(Debug, PartialEq)]
pub enum Outcome {
    Program(u32),
    Timeout,
    Interrupted,
    LaunchError(u32),
    Unavailable,
    RunnerError,
}

impl Outcome {
    pub fn from_reply(record: &[u8]) -> Self {
        if record.len() != 12 || &record[..4] != b"NKR1" {
            return Self::RunnerError;
        }
        let code = u32::from_le_bytes(record[8..].try_into().unwrap());
        match u32::from_le_bytes(record[4..8].try_into().unwrap()) {
            0 => Self::Program(code),
            1 => Self::LaunchError(code),
            _ => Self::RunnerError,
        }
    }

    pub fn shell(&self) -> u8 {
        match self {
            Self::Program(n) => *n as u8,
            Self::Timeout => 124,
            Self::Interrupted => 130,
            _ => 125,
        }
    }

    pub fn json(&self) -> String {
        let (kind, win32) = match self {
            Self::Program(n) => ("program", n.to_string()),
            Self::LaunchError(n) => ("launch-error", n.to_string()),
            Self::Interrupted => ("interrupted", "null".into()),
            Self::Timeout => ("timeout", "null".into()),
            Self::Unavailable => ("unavailable", "null".into()),
            Self::RunnerError => ("runner-error", "null".into()),
        };
        format!(
            "{{\"schema\":1,\"kind\":\"{kind}\",\"win32\":{win32},\"shell\":{}}}\n",
            self.shell()
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_arguments() {
        let args = [
            "",
            "a b",
            "a\"b",
            "Мои проекты",
            "x&y|z;$(echo) %PATH%",
            "end \\",
            "a\\\\\"b",
        ];
        let blob = request("Z:\\tool.exe", &args.map(String::from)).unwrap();
        let data: Vec<_> = blob
            .chunks_exact(2)
            .map(|p| u16::from_le_bytes([p[0], p[1]]))
            .collect();
        let got = String::from_utf16(&data).unwrap();
        let expected = r#""Z:\tool.exe" "" "a b" "a\"b" "Мои проекты" "x&y|z;$(echo) %PATH%" "end \\" "a\\\\\"b""#;
        assert_eq!(got, format!("Z:\\tool.exe\0{expected}\0"));
        assert!(request("file", &["😺".repeat(16500)]).is_err());
        assert!(request("file", &["a\0b".into()]).is_err());
    }

    #[test]
    fn winmain_gets_simple_switches_without_literal_quotes() {
        for flag in ["--save", "--verify", "/S", "-q"] {
            let data = request("Z:\\app.exe", &[flag.into()]).unwrap();
            let expected: Vec<u8> = format!("Z:\\app.exe\0\"Z:\\app.exe\" {flag}\0")
                .encode_utf16()
                .flat_map(u16::to_le_bytes)
                .collect();
            assert_eq!(data, expected);
        }
    }

    #[test]
    fn explicit_paths_only() {
        assert_eq!(
            windows_path(Path::new("/home/neko/Папка 1/Тест.txt")).unwrap(),
            "Z:\\home\\neko\\Папка 1\\Тест.txt"
        );
        for bad in [
            "relative",
            "/tmp/file.",
            "/tmp/bad:ads",
            "/tmp/bad\\name",
            "/a/../b",
        ] {
            assert!(windows_path(Path::new(bad)).is_err());
        }
    }

    #[test]
    fn full_status_preserved_even_if_shell_codes_collide() {
        for n in [0u32, 1, 37, 124, 125, 130, 259, 4660, u32::MAX] {
            let mut answer = b"NKR1\0\0\0\0".to_vec();
            answer.extend(n.to_le_bytes());
            let parsed = Outcome::from_reply(&answer);
            assert_eq!(parsed, Outcome::Program(n));
            assert_eq!(parsed.shell(), (n & 255) as u8);
            assert!(parsed.json().contains(&format!("\"win32\":{n},")));
            answer[4] = 1;
            assert_eq!(Outcome::from_reply(&answer), Outcome::LaunchError(n));
            assert_ne!(Outcome::from_reply(&answer).json(), parsed.json());
            answer[4] = 3;
            assert_eq!(Outcome::from_reply(&answer), Outcome::RunnerError);
        }
        assert_eq!(Outcome::from_reply(b"NKR1"), Outcome::RunnerError);
        assert_ne!(Outcome::Program(124).json(), Outcome::Timeout.json());
        assert_ne!(Outcome::Program(125).json(), Outcome::Unavailable.json());
    }
}
