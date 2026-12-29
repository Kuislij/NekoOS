use super::*;
use std::fs::{self, File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt, symlink};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
const NAME: &str = "Мой Проект.TxT";
const NEXT: &str = "Запасной.txt";

struct Case {
    root: PathBuf,
    src: PathBuf,
    work: PathBuf,
    draft: PathBuf,
    original: PathBuf,
}
impl Case {
    fn new() -> Self {
        static NUMBER: AtomicU64 = AtomicU64::new(0);
        let tag = format!(
            "neko-grant-{}-{}",
            std::process::id(),
            NUMBER.fetch_add(1, Ordering::Relaxed)
        );
        let root = std::env::temp_dir().join(tag);
        let dir = |p: &Path| fs::DirBuilder::new().mode(0o700).create(p).unwrap();
        dir(&root);
        let work = root.join("work");
        let src = root.join("original");
        dir(&src);
        dir(&work);
        let original = src.join(NAME);
        let draft = work.join(NAME);
        fs::write(&original, "start").unwrap();
        fs::write(src.join(NEXT), "other").unwrap();
        Self {
            root,
            src,
            work,
            draft,
            original,
        }
    }
    fn select(&self) -> Selection {
        Selection::new(&self.original, &self.work).unwrap()
    }
    fn edit(&self) -> Session {
        let session = self.select().grant("edit").unwrap();
        assert_eq!(fs::read(&self.draft).unwrap(), b"start");
        assert!(!self.work.join(NEXT).exists());
        fs::write(&self.draft, "new").unwrap();
        session
    }
    fn expect(&self, v: &str) {
        assert_eq!(fs::read_to_string(&self.original).unwrap(), v);
        assert_eq!(fs::read_to_string(self.src.join(NEXT)).unwrap(), "other");
    }
}
impl Drop for Case {
    fn drop(&mut self) {
        if self.root.parent() == Some(std::env::temp_dir().as_path()) && !self.root.is_symlink() {
            fs::remove_dir_all(&self.root).unwrap();
        }
    }
}

#[test]
fn direct_and_atomic_editor_saves_with_reopen() {
    let c = Case::new();
    fs::set_permissions(&c.original, fs::Permissions::from_mode(0o640)).unwrap();
    let mut s = c.edit();
    assert_eq!(s.request("save").unwrap(), "saved");
    assert_eq!(s.request("save").unwrap(), "saved");
    c.expect("new");
    let temp = c.work.join("new.tmp");
    fs::write(&temp, "готово\r\n").unwrap();
    fs::rename(&temp, &c.draft).unwrap();
    assert_eq!(s.request("save").unwrap(), "saved");
    c.expect("готово\r\n");
    assert_eq!(
        fs::metadata(&c.original).unwrap().permissions().mode() & 0o777,
        0o640
    );
    assert_eq!(fs::read_dir(&c.src).unwrap().count(), 2);
}

#[test]
fn wine_replacement_metadata_is_only_accepted_on_private_drafts() {
    let c = Case::new();
    let mut s = c.edit();
    let tmp = c.work.join("new.tmp");
    fs::write(&tmp, "replacement").unwrap();
    let mark = |path: &Path, name: &std::ffi::CStr| {
        let file = File::open(path).unwrap();
        let value = b"0x20";
        // SAFETY: Both strings are live and value.len() bounds the read.
        assert_eq!(
            unsafe {
                libc::fsetxattr(
                    file.as_raw_fd(),
                    name.as_ptr(),
                    value.as_ptr().cast(),
                    value.len(),
                    0,
                )
            },
            0
        );
    };
    mark(&tmp, c"user.DOSATTRIB");
    fs::rename(&tmp, &c.draft).unwrap();
    // The complete replacement must remain recoverable after a Linux edit.
    fs::write(&c.original, "Linux").unwrap();
    assert!(matches!(s.request("save"), Err(Error::Changed)));
    assert_eq!(s.request("copy safe.txt").unwrap(), "copied");
    c.expect("Linux");
    let copied = c.src.join("safe.txt");
    assert_eq!(fs::read_to_string(&copied).unwrap(), "replacement");
    let saved = File::open(copied).unwrap();
    // SAFETY: A zero-length query does not write to the pointer.
    assert_eq!(
        unsafe { libc::flistxattr(saved.as_raw_fd(), std::ptr::null_mut(), 0) },
        0
    );

    let c = Case::new();
    let mut s = c.edit();
    mark(&c.draft, c"user.DOSATTRIB");
    assert_eq!(s.request("save").unwrap(), "saved");
    c.expect("new");
    mark(&c.draft, c"user.other");
    assert!(s.request("save").is_err());
    assert!(s.request("copy another.txt").is_err());
    assert!(!c.src.join("another.txt").exists());
    c.expect("new");

    let c = Case::new();
    mark(&c.original, c"user.DOSATTRIB");
    assert!(Selection::new(&c.original, &c.work).is_err());
    c.expect("start");
}

#[test]
fn read_only_and_explicit_project_do_not_publish_changes() {
    for mode in ["read", "project"] {
        let c = Case::new();
        let mut s = c.select().grant(mode).unwrap();
        assert_eq!(c.work.join(NEXT).exists(), mode == "project");
        fs::set_permissions(&c.draft, fs::Permissions::from_mode(0o600)).unwrap();
        fs::write(&c.draft, "malformed").unwrap();
        assert!(s.request("save").is_err());
        assert!(s.request("copy z.txt").is_err());
        c.expect("start");
    }
}

#[test]
fn busy_then_explicit_retry_retains_the_exact_draft() {
    for record in [false, true] {
        let c = Case::new();
        let mut s = c.edit();
        let holder = OpenOptions::new()
            .read(true)
            .write(true)
            .open(&c.original)
            .unwrap();
        if record {
            let mut l: libc::flock = unsafe { std::mem::zeroed() };
            l.l_type = libc::F_WRLCK as _;
            assert_eq!(
                unsafe { libc::fcntl(holder.as_raw_fd(), libc::F_OFD_SETLK, &l) },
                0
            );
        } else {
            holder.lock().unwrap();
        }
        assert!(matches!(s.request("save"), Err(Error::Busy)));
        c.expect("start");
        drop(holder);
        fs::write(&c.draft, "changed-again").unwrap();
        assert!(s.request("save").is_err());
        assert_eq!(s.request("retry").unwrap(), "saved");
        c.expect("new");
    }
}

#[test]
fn changed_source_preserved_copy_requires_a_new_unambiguous_name() {
    let c = Case::new();
    let mut s = c.edit();
    fs::write(&c.original, "from Linux").unwrap();
    assert!(matches!(s.request("save"), Err(Error::Changed)));
    for cmd in [
        "copy Запасной.txt",
        "copy запасной.TXT",
        "copy ../d.txt",
        "copy .hidden.txt",
        "copy Lpt1.txt",
        "copy bad:stream.txt",
        "copy file.exe",
        "retry",
    ] {
        assert!(s.request(cmd).is_err());
    }
    assert_eq!(s.request("copy Второй текст.txt").unwrap(), "copied");
    assert_eq!(fs::read(c.src.join("Второй текст.txt")).unwrap(), b"new");
    assert!(s.request("save").is_err());
    c.expect("from Linux");
}
#[test]
fn replaced_symlink_or_hardlink_cannot_redirect_a_save() {
    for hard in [true, false] {
        for original in [true, false] {
            let c = Case::new();
            let mut s = c.edit();
            let target = if original { &c.original } else { &c.draft };
            fs::remove_file(target).unwrap();
            let neighbor = c.src.join(NEXT);
            if hard {
                fs::hard_link(&neighbor, target).unwrap();
            } else {
                symlink(&neighbor, target).unwrap();
            }
            assert!(s.request("save").is_err());
            assert_eq!(fs::read(neighbor).unwrap(), b"other");
            if !original {
                c.expect("start");
            }
        }
    }
}

#[test]
fn revoked_or_interrupted_draft_is_private() {
    let c = Case::new();
    let mut s = c.edit();
    assert_eq!(s.request("revoke").unwrap(), "revoked");
    for action in ["save", "retry", "copy test.txt"] {
        assert!(s.request(action).is_err());
    }
    drop(s);
    c.expect("start");
    assert_eq!(fs::read(&c.draft).unwrap(), b"new");
}
#[test]
fn replacing_a_parent_or_identical_source_breaks_the_grant() {
    let c = Case::new();
    let grant = c.select();
    let other = c.root.join("same.txt");
    fs::write(&other, "start").unwrap();
    fs::rename(other, &c.original).unwrap();
    assert!(grant.grant("edit").is_err());
    assert!(!c.draft.exists());
    let mut s = c.edit();
    let moved = c.root.join("moved");
    fs::rename(&c.src, &moved).unwrap();
    symlink(&moved, &c.src).unwrap();
    assert!(s.request("save").is_err());
    assert!(s.request("copy new.txt").is_err());
    c.expect("start");
}

#[test]
fn unsupported_stage_files_utf8_and_aliases_stop_the_operation() {
    let c = Case::new();
    let mut s = c.edit();
    fs::write(&c.draft, [0xff, 0]).unwrap();
    assert!(s.request("save").is_err());
    File::create(&c.draft)
        .unwrap()
        .set_len(1024 * 1024 + 1)
        .unwrap();
    assert!(s.request("save").is_err());
    fs::write(&c.draft, "new").unwrap();
    fs::write(c.work.join("мой ПРОЕКТ.txt"), "wrong").unwrap();
    assert!(s.request("save").is_err());
    c.expect("start");
}
#[test]
fn no_implicit_project_access_to_symlinks() {
    let c = Case::new();
    symlink("/proc/self/status", c.src.join("extra.txt")).unwrap();
    assert!(c.select().grant("project").is_err());
    assert!(fs::read_dir(&c.work).unwrap().next().is_none());
    let _ = c.edit();
    c.expect("start");
}
