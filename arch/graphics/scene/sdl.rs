//! Only the SDL 3.2+ ABI used by the scene. The inventory path never loads a display driver.
use super::{Api, Checked};
use std::ffi::{c_char, c_int, c_long, c_void, CStr};
use std::ptr;

pub type Handle = *mut c_void;
pub type Text = *const c_char;
#[repr(C)]
pub struct Rect(pub f32, pub f32, pub f32, pub f32);

// SDL_Event is a 128-byte union on i686 and x86_64. Read only the common
// type and SDL_KeyboardEvent.key; SDL3 uses the same offsets on both.
#[repr(C, align(8))]
pub struct Event([u32; 32]);
#[derive(Debug, PartialEq, Eq)]
pub enum Input {
    Quit,
    Space,
    Click,
    Size,
    Other,
}
impl Event {
    pub fn input(&self) -> Input {
        match (self.0[0], self.0[7]) {
            (0x100 | 0x210, _) | (0x300, 27) => Input::Quit,
            (0x300, 32) => Input::Space,
            (0x401, _) => Input::Click,
            (0x206 | 0x207, _) => Input::Size,
            _ => Input::Other,
        }
    }
}

#[link(name = "dl")]
extern "C" {
    fn dlopen(name: Text, flags: c_int) -> Handle;
    fn dlclose(lib: Handle) -> c_int;
    fn dlsym(lib: Handle, name: Text) -> Handle;
    fn clock_gettime(id: c_int, t: *mut [c_long; 2]) -> c_int;
    fn setrlimit(resource: c_int, limits: *const [usize; 2]) -> c_int;
}

pub fn disable_core_dumps() -> Checked<()> {
    // RLIMIT_CORE is 4 on both supported Linux targets.
    (unsafe { setrlimit(4, &[0, 0]) } == 0)
        .then_some(())
        .ok_or("core-limit")
}

pub fn cpu_us() -> Checked<u64> {
    let mut t = [0; 2];
    // CLOCK_PROCESS_CPUTIME_ID counts all threads in this process.
    if unsafe { clock_gettime(2, &mut t) } != 0 || t[0] < 0 || !(0..1_000_000_000).contains(&t[1]) {
        return Err("cpu-clock");
    }
    Ok(t[0] as u64 * 1_000_000 + t[1] as u64 / 1000)
}

pub struct Library(Handle);
impl Library {
    pub fn load(name: &'static [u8]) -> Option<Self> {
        let cstr = CStr::from_bytes_with_nul(name).ok()?;
        let handle = unsafe { dlopen(cstr.as_ptr(), 2) };
        (!handle.is_null()).then(|| Self(handle))
    }
    pub fn symbol(&self, name: &'static [u8]) -> Option<Handle> {
        let name = CStr::from_bytes_with_nul(name).ok()?;
        let address = unsafe { dlsym(self.0, name.as_ptr()) };
        (!address.is_null()).then_some(address)
    }
}
impl Drop for Library {
    fn drop(&mut self) {
        unsafe {
            dlclose(self.0);
        }
    }
}

// A fixed list of extern "C" function signatures from the SDL3 headers.
// The library remains alive for the lifetime of the table.
macro_rules! api {
    ($($name:ident($($arg:ty),*) -> $ret:ty;)*) => {
        #[allow(non_snake_case)]
        pub struct Sdl {
            _lib: Library,
            $(pub $name:unsafe extern "C" fn($($arg),*)->$ret,)*
        }
        impl Sdl {
            fn load() -> Checked<Self> {
                let lib=Library::load(b"libSDL3.so.0\0").ok_or("sdl-library")?;
                Ok(Self {
                    $($name: {
                        let address=lib.symbol(concat!("SDL_",stringify!($name),"\0").as_bytes()).ok_or("sdl-symbols")?;
                        unsafe {std::mem::transmute::<Handle,unsafe extern "C" fn($($arg),*)->$ret>(address)}
                    },)*
                    _lib:lib,
                })
            }
        }
    }
}
api! {
    GetVersion()->i32;
    Init(u32)->bool;
    Quit()->();
    CreateWindow(Text,i32,i32,u64)->Handle;
    DestroyWindow(Handle)->();
    SetWindowSize(Handle,i32,i32)->bool;
    SetWindowTitle(Handle,Text)->bool;
    CreateRenderer(Handle,Text)->Handle;
    DestroyRenderer(Handle)->();
    GetRendererName(Handle)->Text;
    GetCurrentVideoDriver()->Text;
    GetRenderVSync(Handle,*mut i32)->bool;
    GetRenderOutputSize(Handle,*mut i32,*mut i32)->bool;
    GetRendererProperties(Handle)->u32;
    GetPointerProperty(u32,Text,Handle)->Handle;
    GL_GetProcAddress(Text)->Handle;
    GL_ExtensionSupported(Text)->bool;
    Vulkan_GetVkGetInstanceProcAddr()->Handle;
    SetRenderDrawColor(Handle,u8,u8,u8,u8)->bool;
    RenderClear(Handle)->bool;
    RenderFillRect(Handle,*const Rect)->bool;
    RenderDebugText(Handle,f32,f32,Text)->bool;
    RenderReadPixels(Handle,Handle)->Handle;
    ReadSurfacePixel(Handle,i32,i32,*mut u8,*mut u8,*mut u8,*mut u8)->bool;
    DestroySurface(Handle)->();
    RenderPresent(Handle)->bool;
    PollEvent(*mut Event)->bool;
    PushEvent(*mut Event)->bool;
}

pub unsafe fn string(raw: Text) -> Checked<String> {
    if raw.is_null() {
        return Err("missing-name");
    }
    CStr::from_ptr(raw)
        .to_str()
        .map(str::to_owned)
        .map_err(|_| "invalid-name")
}

pub struct Window {
    pub s: Sdl,
    pub renderer: Handle,
    window: Handle,
}

impl Window {
    pub fn open(api: Api) -> Checked<Self> {
        let mut this = Self {
            s: Sdl::load()?,
            renderer: ptr::null_mut(),
            window: ptr::null_mut(),
        };
        let s = &this.s;
        unsafe {
            if !(3_002_000..4_000_000).contains(&(s.GetVersion)()) {
                return Err("sdl-version");
            }
            if !(s.Init)(0x20) {
                return Err("display");
            }
            let (flags, name) = match api {
                Api::Gl => (2, b"opengl\0"),
                Api::Vk => (0x1000_0000, b"vulkan\0"),
            };
            this.window = (s.CreateWindow)(b"NekoOS\0".as_ptr().cast(), 448, 252, flags | 0x20);
            if this.window.is_null() {
                return Err("window");
            }
            this.renderer = (s.CreateRenderer)(this.window, name.as_ptr().cast());
            if this.renderer.is_null() {
                return Err("renderer");
            }
            if string((s.GetRendererName)(this.renderer))? != api.name() {
                return Err("backend-changed");
            }
        }
        Ok(this)
    }
    pub fn version(&self) -> i32 {
        unsafe { (self.s.GetVersion)() }
    }
    pub fn video_driver(&self) -> Checked<String> {
        unsafe { string((self.s.GetCurrentVideoDriver)()) }
    }
    pub fn vsync(&self) -> Checked<i32> {
        let mut n = 0;
        unsafe { (self.s.GetRenderVSync)(self.renderer, &mut n) }
            .then_some(n)
            .ok_or("vsync")
    }
    pub fn title(&self, value: &str) -> Checked<()> {
        let text = std::ffi::CString::new(value).map_err(|_| "window-title")?;
        unsafe { (self.s.SetWindowTitle)(self.window, text.as_ptr()) }
            .then_some(())
            .ok_or("window-title")
    }
    pub fn resize(&self) -> Checked<()> {
        unsafe { (self.s.SetWindowSize)(self.window, 576, 324) }
            .then_some(())
            .ok_or("resize")
    }
    pub fn size(&self) -> Checked<(i32, i32)> {
        let (mut w, mut h) = (0, 0);
        unsafe { (self.s.GetRenderOutputSize)(self.renderer, &mut w, &mut h) }
            .then_some((w, h))
            .ok_or("size")
    }
    pub fn events(&self) -> impl Iterator<Item = Input> + '_ {
        std::iter::from_fn(|| {
            let mut e = Event([0; 32]);
            unsafe { (self.s.PollEvent)(&mut e) }.then(|| e.input())
        })
    }
    pub fn automate(&self) -> Checked<()> {
        // Only used in explicit automatic mode and labelled as synthetic in the report.
        let mut e = Event([0; 32]);
        e.0[0] = 0x300;
        e.0[6] = 44; // SDL_SCANCODE_SPACE
        e.0[7] = 32;
        e.0[9] = 1; // down
        unsafe { (self.s.PushEvent)(&mut e) }
            .then_some(())
            .ok_or("inject")
    }
    pub fn present(&self) -> Checked<()> {
        unsafe { (self.s.RenderPresent)(self.renderer) }
            .then_some(())
            .ok_or("present")
    }
}

impl Drop for Window {
    fn drop(&mut self) {
        unsafe {
            if !self.renderer.is_null() {
                (self.s.DestroyRenderer)(self.renderer);
            }
            if !self.window.is_null() {
                (self.s.DestroyWindow)(self.window);
            }
            (self.s.Quit)();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn event_layout_and_key_handling() {
        assert_eq!(std::mem::size_of::<Event>(), 128);
        let mut e = Event([0; 32]);
        for (ty, code, result) in [
            (0x300, 32, Input::Space),
            (0x300, 27, Input::Quit),
            (0x301, 32, Input::Other),
            (0x401, 0, Input::Click),
            (0x206, 0, Input::Size),
            (0x210, 0, Input::Quit),
        ] {
            e.0[0] = ty;
            e.0[7] = code;
            assert_eq!(e.input(), result);
        }
    }
}
