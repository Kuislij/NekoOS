//! Inspect the context/device actually used to render. Never guess from device zero.
use super::{
    sdl::{self, Handle, Library, Text, Window},
    Api, Checked,
};
use std::mem::transmute;
use std::ptr;

#[derive(PartialEq, Eq)]
pub struct Adapter {
    pub name: String,
    pub version: String,
    pub class: &'static str,
    pub pci: Option<(u16, u16)>,
    // Optional evidence for GLX drivers without GLX_MESA_query_renderer.
    // Only compared inside this process. Never emit or format this field.
    pub gl_device: Option<[u8; 16]>,
}

fn pci(vendor: u32, device: u32) -> Option<(u16, u16)> {
    ((1..0xffff).contains(&vendor) && (1..0xffff).contains(&device))
        .then_some((vendor as u16, device as u16))
}

fn glx() -> Option<(u32, u32, u32)> {
    // GLVND can return a non-null stub even for unsupported entry points.
    // Require a current GLX context and the exact extension on this display.
    let x = Library::load(b"libGLX.so.0\0")?;
    let xlib = Library::load(b"libX11.so.6\0")?;
    unsafe {
        let context = transmute::<Handle, unsafe extern "C" fn() -> Handle>(
            x.symbol(b"glXGetCurrentContext\0")?,
        );
        if context().is_null() {
            return None;
        }
        let current = transmute::<Handle, unsafe extern "C" fn() -> Handle>(
            x.symbol(b"glXGetCurrentDisplay\0")?,
        );
        let display = current();
        if display.is_null() {
            return None;
        }
        let screen = transmute::<Handle, unsafe extern "C" fn(Handle) -> i32>(
            xlib.symbol(b"XDefaultScreen\0")?,
        );
        let extensions = transmute::<Handle, unsafe extern "C" fn(Handle, i32) -> Text>(
            x.symbol(b"glXQueryExtensionsString\0")?,
        );
        let list = sdl::string(extensions(display, screen(display))).ok()?;
        if !list
            .split_ascii_whitespace()
            .any(|e| e == "GLX_MESA_query_renderer")
        {
            return None;
        }
        let lookup = transmute::<Handle, unsafe extern "C" fn(*const u8) -> Handle>(
            x.symbol(b"glXGetProcAddress\0")?,
        );
        let address = lookup(b"glXQueryCurrentRendererIntegerMESA\0".as_ptr());
        if address.is_null() {
            return None;
        }
        let query = transmute::<Handle, unsafe extern "C" fn(i32, *mut u32) -> i32>(address);
        let get = |key| {
            let mut value = 0;
            (query(key, &mut value) != 0).then_some(value)
        };
        Some((get(0x8186)?, get(0x8183)?, get(0x8184)?))
    }
}

fn current_gl_device(w: &Window) -> Option<[u8; 16]> {
    // EXT_memory_object (Khronos EXT_external_objects). Do not use a
    // loader's stub for an extension the active context does not expose.
    unsafe {
        if !(w.s.GL_ExtensionSupported)(b"GL_EXT_memory_object\0".as_ptr().cast()) {
            return None;
        }
        let proc = |name: &'static [u8]| {
            let addr = (w.s.GL_GetProcAddress)(name.as_ptr().cast());
            (!addr.is_null()).then_some(addr)
        };
        let get =
            transmute::<Handle, unsafe extern "C" fn(u32, *mut i32)>(proc(b"glGetIntegerv\0")?);
        let read = transmute::<Handle, unsafe extern "C" fn(u32, u32, *mut u8)>(proc(
            b"glGetUnsignedBytei_vEXT\0",
        )?);
        let mut count = 0;
        get(0x9596, &mut count); // GL_NUM_DEVICE_UUIDS_EXT
        if count != 1 {
            return None;
        }
        let mut id = [0; 16];
        read(0x9597, 0, id.as_mut_ptr()); // GL_DEVICE_UUID_EXT
        (id != [0; 16]).then_some(id)
    }
}

fn opengl(w: &Window) -> Checked<Adapter> {
    let (name, version, vendor) = unsafe {
        let address = (w.s.GL_GetProcAddress)(b"glGetString\0".as_ptr().cast());
        if address.is_null() {
            return Err("gl-context");
        }
        let read = transmute::<Handle, unsafe extern "C" fn(u32) -> Text>(address);
        (
            sdl::string(read(0x1f01))?,
            sdl::string(read(0x1f02))?,
            sdl::string(read(0x1f00)).ok(),
        )
    };
    let (class, pci) = match if w.video_driver()? == "x11" {
        glx()
    } else {
        None
    } {
        Some((0, _, _)) => ("cpu", None),
        Some((1, v, d)) => ("accelerated", pci(v, d)),
        _ => ("unknown", None),
    };
    Ok(Adapter {
        name,
        version,
        class,
        pci,
        gl_device: if class == "unknown" && vendor.as_deref() == Some("NVIDIA Corporation") {
            current_gl_device(w)
        } else {
            None
        },
    })
}

// Stable Vulkan 1.0 core ABI. Only read the fixed-size header. The rest holds
// pipelineCacheUUID, limits and sparseProperties; no UUID is inspected or logged.
// Storage exceeds the full VkPhysicalDeviceProperties on both x86 targets.
#[repr(C, align(8))]
struct Properties {
    api: u32,
    driver: u32,
    vendor: u32,
    device: u32,
    kind: u32,
    name: [u8; 256],
    rest: [u8; 1024],
}

fn vulkan(w: &Window) -> Checked<Adapter> {
    let s = &w.s;
    unsafe {
        let id = (s.GetRendererProperties)(w.renderer);
        if id == 0 {
            return Err("vk-properties");
        }
        let instance = (s.GetPointerProperty)(
            id,
            b"SDL.renderer.vulkan.instance\0".as_ptr().cast(),
            ptr::null_mut(),
        );
        let device = (s.GetPointerProperty)(
            id,
            b"SDL.renderer.vulkan.physical_device\0".as_ptr().cast(),
            ptr::null_mut(),
        );
        let address = (s.Vulkan_GetVkGetInstanceProcAddr)();
        if instance.is_null() || device.is_null() || address.is_null() {
            return Err("vk-device");
        }
        let lookup = transmute::<Handle, unsafe extern "C" fn(Handle, Text) -> Handle>(address);
        let address = lookup(instance, b"vkGetPhysicalDeviceProperties\0".as_ptr().cast());
        if address.is_null() {
            return Err("vk-properties");
        }
        let get = transmute::<Handle, unsafe extern "C" fn(Handle, *mut Properties)>(address);
        let mut p: Properties = std::mem::zeroed();
        get(device, &mut p);
        let length = p.name.iter().position(|b| *b == 0).ok_or("vk-name")?;
        let name = std::str::from_utf8(&p.name[..length])
            .map_err(|_| "vk-name")?
            .to_owned();
        let version = format!(
            "{}.{}.{} ({})",
            (p.api >> 22) & 127,
            (p.api >> 12) & 1023,
            p.api & 4095,
            p.driver
        );
        let class = match p.kind {
            1 => "integrated",
            2 => "discrete",
            3 => "virtual",
            4 => "cpu",
            _ => "unknown",
        };
        Ok(Adapter {
            name,
            version,
            class,
            pci: pci(p.vendor, p.device),
            gl_device: None,
        })
    }
}

pub fn current(w: &Window, api: Api) -> Checked<Adapter> {
    let mut device = match api {
        Api::Gl => opengl(w)?,
        Api::Vk => vulkan(w)?,
    };
    if device.name.trim().is_empty() || device.version.trim().is_empty() {
        return Err("missing-name");
    }
    let name = device.name.to_ascii_lowercase();
    if [
        "llvmpipe",
        "softpipe",
        "swrast",
        "software rasterizer",
        "swiftshader",
        "lavapipe",
    ]
    .iter()
    .any(|n| name.contains(n))
    {
        device.class = "cpu";
        device.pci = None;
        device.gl_device = None;
    }
    Ok(device)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn non_pci_vulkan_ids_cannot_be_truncated_to_card_ids() {
        assert_eq!(pci(0x10005, 0x1000), None);
        assert_eq!(pci(0x8086, 0xffff), None);
        assert_eq!(pci(0x10de, 0x25a2), Some((0x10de, 0x25a2)));
        assert!(std::mem::size_of::<Properties>() >= 824);
    }
}
