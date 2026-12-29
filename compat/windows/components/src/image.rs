//! Read PE metadata only. DLL names and manifest declarations are evidence,
//! never instructions to load code or to look up libraries on the host.
use crate::{MAX_CONFIG, Result, ensure};
use object::read::pe::{ImageNtHeaders, PeFile, PeFile32, PeFile64};
use object::{FileKind, LittleEndian as LE, pe};

pub struct Image<'a> {
    pub machine: &'static str,
    pub arch: &'static str,
    pub dll: bool,
    pub managed: bool,
    pub imports: Vec<(String, &'static str)>,
    pub manifests: Vec<&'a [u8]>,
}

fn name(data: &[u8]) -> Result<String> {
    ensure(
        !data.is_empty()
            && data.len() <= 256
            && data.iter().all(|b| b.is_ascii_graphic() || *b == b' ')
            && !data.iter().any(|b| b"/\\:".contains(b)),
        "Неподдерживаемое имя импортируемой библиотеки.",
    )?;
    Ok(std::str::from_utf8(data)?.to_ascii_lowercase())
}

fn bitness(machine: &'static str, flags: Option<u32>) -> &'static str {
    match flags {
        Some(f) if machine == "x86" && f & pe::COMIMAGE_FLAGS_ILONLY != 0 => {
            if f & pe::COMIMAGE_FLAGS_32BITPREFERRED != 0 {
                "anycpu-prefers-x86"
            } else if f & pe::COMIMAGE_FLAGS_32BITREQUIRED != 0 {
                "x86"
            } else {
                "anycpu"
            }
        }
        _ => machine,
    }
}

fn collect<'a, P: ImageNtHeaders>(image: PeFile<'a, P>, expected: u16) -> Result<Image<'a>> {
    let header = image.nt_headers().file_header();
    let machine = match (header.machine.get(LE), expected) {
        (pe::IMAGE_FILE_MACHINE_I386, 32) => "x86",
        (pe::IMAGE_FILE_MACHINE_AMD64, 64) => "x64",
        _ => return Err("Поддерживаются только PE x86 и x64.".into()),
    };
    ensure(
        (1..=96).contains(&header.number_of_sections.get(LE))
            && header.characteristics.get(LE) & pe::IMAGE_FILE_EXECUTABLE_IMAGE != 0,
        "Неверный заголовок PE.",
    )?;
    let data = image.data();
    let sections = image.section_table();
    for section in sections.iter() {
        let start = section.pointer_to_raw_data.get(LE) as usize;
        let size = section.size_of_raw_data.get(LE) as usize;
        ensure(
            size == 0
                || start
                    .checked_add(size)
                    .is_some_and(|end| start != 0 && end <= data.len()),
            "Неполная секция PE.",
        )?;
    }
    let dirs = image.data_directories();
    let flags = if let Some(clr) = image.data_directory(pe::IMAGE_DIRECTORY_ENTRY_COM_DESCRIPTOR) {
        let raw = clr.data(data, &sections)?;
        ensure(
            raw.len() >= 72 && u32::from_le_bytes(raw[0..4].try_into()?) == 72,
            "Неполный заголовок CLR.",
        )?;
        Some(u32::from_le_bytes(raw[16..20].try_into()?))
    } else {
        None
    };
    let mut imports = Vec::new();
    if let Some(table) = image.import_table()? {
        let mut it = table.descriptors()?;
        while let Some(item) = it.next()? {
            ensure(imports.len() < 512, "Слишком много импортов PE.")?;
            imports.push((name(table.name(item.name.get(LE))?)?, "load"));
        }
    }
    if let Some(table) = dirs.delay_load_import_table(data, &sections)? {
        let mut it = table.descriptors()?;
        while let Some(item) = it.next()? {
            ensure(
                imports.len() < 512 && item.attributes.get(LE) == 1,
                "Неизвестный формат отложенных импортов.",
            )?;
            imports.push((name(table.name(item.dll_name_rva.get(LE))?)?, "delay-load"));
        }
    }
    let mut manifests = Vec::new();
    if let Some(tree) = dirs.resource_directory(data, &sections)? {
        // Exactly type -> name -> language. Do not follow arbitrary resource recursion.
        let mut budget = 0;
        for kind in tree.root()?.entries {
            if kind.name_or_id().id() != Some(pe::RT_MANIFEST) {
                continue;
            }
            let groups = kind
                .data(tree)?
                .table()
                .ok_or("Неверная таблица манифеста.")?;
            budget += groups.entries.len();
            ensure(budget <= 32, "Слишком много имён манифеста.")?;
            for item in groups.entries {
                let langs = item.data(tree)?.table().ok_or("Нет языка манифеста.")?;
                for lang in langs.entries {
                    let part = lang
                        .data(tree)?
                        .data()
                        .ok_or("Отсутствует текст манифеста.")?;
                    let size = part.size.get(LE) as usize;
                    ensure(
                        manifests.len() < 16 && (1..=MAX_CONFIG).contains(&size),
                        "Недопустимый размер манифеста.",
                    )?;
                    let xml = sections
                        .pe_data_at(data, part.offset_to_data.get(LE))
                        .and_then(|b| b.get(..size))
                        .ok_or("Манифест выходит за границы PE.")?;
                    manifests.push(xml);
                }
            }
        }
    }
    Ok(Image {
        machine,
        arch: bitness(machine, flags),
        managed: flags.is_some(),
        dll: header.characteristics.get(LE) & pe::IMAGE_FILE_DLL != 0,
        imports,
        manifests,
    })
}

pub fn inspect(data: &[u8]) -> Result<Image<'_>> {
    match FileKind::parse(data)? {
        FileKind::Pe32 => collect(PeFile32::parse(data)?, 32),
        FileKind::Pe64 => collect(PeFile64::parse(data)?, 64),
        _ => Err("Выбранный файл не является PE.".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn clr_machine_is_not_always_the_process_architecture() {
        assert_eq!(bitness("x86", Some(1)), "anycpu");
        assert_eq!(bitness("x86", Some(3)), "x86");
        assert_eq!(bitness("x86", Some(0x20003)), "anycpu-prefers-x86");
        assert_eq!(bitness("x64", Some(1)), "x64");
        assert_eq!(bitness("x86", None), "x86");
    }
    #[test]
    fn no_library_paths_or_malformed_images() {
        assert!(name(b"../X.dll").is_err());
        assert!(name(b"C:\\X.dll").is_err());
        assert!(name(b"\0").is_err());
        assert_eq!(name(b"MSVCP140.DLL").unwrap(), "msvcp140.dll");
        assert!(inspect(b"MZ").is_err());
    }
}
