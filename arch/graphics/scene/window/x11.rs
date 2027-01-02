//! A private XCB connection. Ask the local server who owns the focused
//! drawable. No titles, screenshots, input events or client-supplied PID.
//! ABI: libxcb 1.17, X-Resource 1.2, Present 1.0, Damage 1.1.
use super::super::{
    sdl::{Handle, Library, Text},
    Checked,
};
use std::ffi::c_void;
use std::ptr;

#[repr(C)]
struct Cookie {
    sequence: u32,
}
#[repr(C)]
struct Spec {
    window: u32,
    mask: u32,
}

macro_rules! api {
    ($name:ident, $soname:literal, { $($f:ident($($arg:ty),*) -> $ret:ty;)* }) => {
        struct $name {
            _lib: Library,
            $($f: unsafe extern "C" fn($($arg),*) -> $ret,)*
        }
        impl $name {
            fn load() -> Checked<Self> {
                let lib = Library::load(concat!($soname, "\0").as_bytes()).ok_or("xcb-library")?;
                Ok(Self {
                    $($f: {
                        let p = lib.symbol(concat!("xcb_", stringify!($f), "\0").as_bytes())
                            .ok_or("xcb-symbol")?;
                        unsafe {std::mem::transmute::<Handle, unsafe extern "C" fn($($arg),*) -> $ret>(p)}
                    },)*
                    _lib: lib,
                })
            }
        }
    }
}

api!(Xcb, "libxcb.so.1", {
    connect(Text,*mut i32)->Handle;
    connection_has_error(Handle)->i32;
    disconnect(Handle)->();
    generate_id(Handle)->u32;
    get_input_focus(Handle)->Cookie;
    get_input_focus_reply(Handle,Cookie,*mut Handle)->Handle;
    query_extension(Handle,u16,Text)->Cookie;
    query_extension_reply(Handle,Cookie,*mut Handle)->Handle;
    request_check(Handle,Cookie)->Handle;
    poll_for_event(Handle)->Handle;
    flush(Handle)->i32;
});
api!(Res, "libxcb-res.so.0", {
    res_query_version(Handle,u8,u8)->Cookie;
    res_query_version_reply(Handle,Cookie,*mut Handle)->Handle;
    res_query_client_ids(Handle,u32,*const Spec)->Cookie;
    res_query_client_ids_reply(Handle,Cookie,*mut Handle)->Handle;
});
api!(Present, "libxcb-present.so.0", {
    present_query_version(Handle,u32,u32)->Cookie;
    present_query_version_reply(Handle,Cookie,*mut Handle)->Handle;
    present_select_input_checked(Handle,u32,u32,u32)->Cookie;
});
api!(Damage, "libxcb-damage.so.0", {
    damage_query_version(Handle,u32,u32)->Cookie;
    damage_query_version_reply(Handle,Cookie,*mut Handle)->Handle;
    damage_create_checked(Handle,u32,u32,u8)->Cookie;
    damage_subtract(Handle,u32,u32,u32)->Cookie;
});

extern "C" {
    fn free(item: *mut c_void);
}

// XCB replies, errors and events always include a 32-byte wire prefix.
// Only inspect the fixed fields needed here. XCB owns the connection,
// while callers own and must free each packet.
struct Packet(Handle);
impl Packet {
    fn head(&self) -> &[u8; 32] {
        unsafe { &*self.0.cast::<[u8; 32]>() }
    }
    unsafe fn reply(p: Handle) -> Checked<Self> {
        if p.is_null() {
            return Err("xcb-reply");
        }
        let packet = Self(p);
        if packet.head()[0] != 1 {
            return Err("xcb-reply");
        }
        Ok(packet)
    }
}
impl Drop for Packet {
    fn drop(&mut self) {
        unsafe { free(self.0) };
    }
}

fn word(bytes: &[u8], i: usize) -> u32 {
    u32::from_ne_bytes([bytes[i], bytes[i + 1], bytes[i + 2], bytes[i + 3]])
}
fn short(bytes: &[u8], i: usize) -> u16 {
    u16::from_ne_bytes([bytes[i], bytes[i + 1]])
}

pub(super) struct Server {
    x: Xcb,
    res: Res,
    present: Present,
    damage: Damage,
    conn: Handle,
}

impl Drop for Server {
    fn drop(&mut self) {
        unsafe { (self.x.disconnect)(self.conn) };
    }
}

impl Server {
    pub fn open() -> Checked<Self> {
        let display = std::env::var("DISPLAY").map_err(|_| "display")?;
        let local = display.strip_prefix(':').ok_or("display")?;
        if local.is_empty() || !local.bytes().all(|c| c.is_ascii_digit() || c == b'.') {
            return Err("display");
        }
        let (x, res, present, damage) = (
            Xcb::load()?,
            Res::load()?,
            Present::load()?,
            Damage::load()?,
        );
        unsafe {
            let conn = (x.connect)(ptr::null(), ptr::null_mut());
            if conn.is_null() {
                return Err("display");
            }
            let server = Self {
                x,
                res,
                present,
                damage,
                conn,
            };
            if (server.x.connection_has_error)(conn) != 0 {
                return Err("display");
            }
            let version = Packet::reply((server.res.res_query_version_reply)(
                conn,
                (server.res.res_query_version)(conn, 1, 2),
                ptr::null_mut(),
            ))?;
            if (short(version.head(), 8), short(version.head(), 10)) < (1, 2) {
                return Err("owner");
            }
            Ok(server)
        }
    }

    fn extension(&self, name: &'static [u8]) -> Checked<(u8, u8)> {
        let reply = unsafe {
            let query =
                (self.x.query_extension)(self.conn, name.len() as u16, name.as_ptr().cast());
            Packet::reply((self.x.query_extension_reply)(
                self.conn,
                query,
                ptr::null_mut(),
            ))?
        };
        let row = reply.head();
        if row[8] != 1 || row[9] < 128 {
            return Err("extension");
        }
        Ok((row[9], row[10]))
    }

    fn check(&self, cookie: Cookie) -> Checked<()> {
        unsafe {
            let error = (self.x.request_check)(self.conn, cookie);
            if !error.is_null() {
                free(error);
                return Err("selection");
            }
        }
        Ok(())
    }

    pub fn focus(&self) -> Checked<u32> {
        let reply = unsafe {
            Packet::reply((self.x.get_input_focus_reply)(
                self.conn,
                (self.x.get_input_focus)(self.conn),
                ptr::null_mut(),
            ))?
        };
        let window = word(reply.head(), 8);
        if window <= 1 {
            return Err("focus");
        }
        Ok(window)
    }

    pub fn owner(&self, window: u32) -> Checked<u32> {
        let spec = Spec { window, mask: 2 }; // XCB_RES_CLIENT_ID_MASK_LOCAL_CLIENT_PID
        let reply = unsafe {
            Packet::reply((self.res.res_query_client_ids_reply)(
                self.conn,
                (self.res.res_query_client_ids)(self.conn, 1, &spec),
                ptr::null_mut(),
            ))?
        };
        if word(reply.head(), 4) != 4 || word(reply.head(), 8) != 1 {
            return Err("owner");
        }
        // Exactly four extra 32-bit words. One spec, length in bytes, one PID.
        let record = unsafe { &*reply.0.cast::<u8>().add(32).cast::<[u8; 16]>() };
        let pid = word(record, 12);
        if word(record, 4) != 2 || word(record, 8) != 4 || !(2..=4194304).contains(&pid) {
            return Err("owner");
        }
        Ok(pid)
    }

    pub fn subscribe(&self, window: u32) -> Checked<Events> {
        let (opcode, _) = self.extension(b"Present")?;
        let (_, notify) = self.extension(b"DAMAGE")?;
        if !(64..128).contains(&notify) {
            return Err("extension");
        }
        unsafe {
            let conn = self.conn;
            Packet::reply((self.present.present_query_version_reply)(
                conn,
                (self.present.present_query_version)(conn, 1, 0),
                ptr::null_mut(),
            ))?;
            Packet::reply((self.damage.damage_query_version_reply)(
                conn,
                (self.damage.damage_query_version)(conn, 1, 1),
                ptr::null_mut(),
            ))?;
            let eid = (self.x.generate_id)(conn);
            let damage = (self.x.generate_id)(conn);
            self.check((self.present.present_select_input_checked)(
                conn, eid, window, 2,
            ))?;
            // Own a separate damage object. Coalesce changes until acknowledged.
            self.check((self.damage.damage_create_checked)(conn, damage, window, 3))?;
            Ok(Events {
                window,
                eid,
                opcode,
                damage,
                notify,
                ..Default::default()
            })
        }
    }

    pub fn collect(&self, state: &mut Events) -> Checked<()> {
        for _ in 0..2048 {
            let raw = unsafe { (self.x.poll_for_event)(self.conn) };
            if raw.is_null() {
                return Ok(());
            }
            let packet = Packet(raw);
            if state.observe(packet.head())? {
                unsafe {
                    (self.damage.damage_subtract)(self.conn, state.damage, 0, 0);
                    (self.x.flush)(self.conn);
                }
            }
        }
        Err("overflow")
    }
}

#[derive(Default)]
pub(super) struct Events {
    window: u32,
    eid: u32,
    opcode: u8,
    damage: u32,
    notify: u8,
    last: u64,
    pub presented: u32,
    pub updates: u32,
}

impl Events {
    // Return true only to acknowledge our own damage object.
    fn observe(&mut self, bytes: &[u8; 32]) -> Checked<bool> {
        if bytes[0] == 0 {
            return Err("xcb-event");
        }
        if bytes[0] == self.notify && word(bytes, 4) == self.window && word(bytes, 8) == self.damage
        {
            // The first event includes pre-existing contents.
            self.updates = self.updates.saturating_add(1);
            return Ok(true);
        }
        // Real PresentCompleteNotify, Pixmap (not NotifyMSC), copy, flip or
        // suboptimal copy (not Skip). Ignore synthetic events and duplicates.
        if bytes[0] == 35
            && bytes[1] == self.opcode
            && word(bytes, 4) >= 2
            && short(bytes, 8) == 1
            && bytes[10] == 0
            && matches!(bytes[11], 0 | 1 | 3)
            && word(bytes, 12) == self.eid
            && word(bytes, 16) == self.window
        {
            let time = u64::from_ne_bytes(bytes[24..32].try_into().unwrap());
            if time > self.last {
                self.last = time;
                self.presented = self.presented.saturating_add(1);
            }
        }
        Ok(false)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_our_real_presented_pixmaps_and_distinct_times() {
        let mut state = Events {
            window: 4,
            eid: 5,
            opcode: 141,
            damage: 6,
            notify: 90,
            ..Default::default()
        };
        let mut p = [0u8; 32];
        p[0] = 35;
        p[1] = 141;
        p[4] = 2;
        p[8] = 1;
        p[12] = 5;
        p[16] = 4;
        p[24] = 9;
        for (index, value) in [
            (0, 163),
            (1, 140),
            (4, 1),
            (8, 2),
            (10, 1),
            (11, 2),
            (11, 4),
            (12, 4),
            (16, 5),
            (24, 0),
        ] {
            let mut other = p;
            other[index] = value;
            assert!(!state.observe(&other).unwrap());
        }
        assert_eq!(state.presented, 0);
        for (mode, time) in [(0, 9), (1, 9), (1, 10), (3, 11), (0, 10)] {
            p[11] = mode;
            p[24] = time;
            assert!(!state.observe(&p).unwrap());
        }
        assert_eq!(state.presented, 3);
        assert!(state.observe(&[0; 32]).is_err());
        let mut d = [0u8; 32];
        d[0] = 90;
        d[4] = 4;
        d[8] = 6;
        assert!(state.observe(&d).unwrap());
        d[8] = 7;
        assert!(!state.observe(&d).unwrap());
        d[8] = 6;
        d[0] |= 128;
        assert!(!state.observe(&d).unwrap());
        assert_eq!(state.updates, 1);
    }
}
