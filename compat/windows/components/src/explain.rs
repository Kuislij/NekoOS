//! Text view of the same in-process plan as the JSON command. No plan is
//! accepted from the application or from a file on disk.
use super::Result;
use serde_json::Value;
use std::fmt::Write;

fn reason(key: &str) -> &'static str {
    match key {
        "incompatible-local-dll" => {
            "Разрядность соседней DLL не совпадает с программой. Проверьте комплект у издателя."
        }
        "check-local-vc-first" => "Сначала проверьте библиотеку Visual C++ из комплекта программы.",
        "confirm-actual-process-architecture" | "unknown-dotnet-process" | "unknown-vc-process" => {
            "Нужно уточнить разрядность процесса, который использует библиотеку."
        }
        "confirm-dotnet-host-resolution" => "Уточните, какую версию выберет загрузчик .NET.",
        "confirm-mono-behaviour" => {
            "Wine Mono подходит для проверки .NET Framework. Нужен запуск в отдельном профиле."
        }
        "confirm-wine-api-at-runtime" => {
            "В Wine есть библиотеки с этими именами. Требуемые функции нужно проверить при запуске."
        }
        "conflicting-runtime-declarations" => {
            "В файлах указаны разные семейства .NET. Проверьте комплект программы."
        }
        "dotnet-line-out-of-support" => {
            "Поддержка этой ветки .NET завершилась. Запросите обновлённую сборку программы."
        }
        "explicit-runtime-policy" => {
            "В программе заданы правила выбора версии .NET. Нужно проверить их вручную."
        }
        "minimum-vc-runtime-version" => {
            "Уточните минимальную версию Visual C++ у разработчика программы."
        }
        "need-runtime-declaration" => {
            "Выберите вместе с программой её .config или .runtimeconfig.json."
        }
        "no-static-runtime-candidate" => {
            "Явных требований к среде не найдено. Некоторые библиотеки нужны только при работе."
        }
        "review-sxs-identity" => {
            "Проверьте точную версию и архитектуру сборки Visual C++ в манифесте."
        }
        "runtime-bundled-with-application" => {
            "Программа заявляет собственную среду. Проверьте комплект файлов."
        }
        "unreviewed-dotnet-family"
        | "unreviewed-dotnet-version"
        | "unreviewed-framework-version" => {
            "Для запрошенной среды .NET в каталоге нет проверенного варианта."
        }
        "unreviewed-vc-family" => {
            "Для этой версии Visual C++ в каталоге нет проверенного варианта."
        }
        "vc-archived-copy-only" => "Для Visual C++ доступна только сверка уже имеющегося файла.",
        _ => "Уточните требования у разработчика приложения.",
    }
}

pub fn render(result: &Value) -> Result<String> {
    let mut out = String::new();
    writeln!(
        out,
        "Проверка без запуска, загрузки и установки · каталог от {}",
        result["reviewed"].as_str().ok_or("Нет даты.")?
    )?;
    for plan in result["plans"].as_array().ok_or("Нет плана.")? {
        writeln!(
            out,
            "\n{} · {}",
            plan["file"],
            plan["process"].as_str().ok_or("Нет архитектуры.")?
        )?;
        for (family, list) in plan["alternatives"].as_object().ok_or("Нет вариантов.")?
        {
            let label = match family.as_str() {
                "framework" => ".NET Framework",
                "dotnet" => ".NET",
                "vc14" => "Visual C++ v14",
                _ => return Err("Неизвестная среда.".into()),
            };
            writeln!(out, "  {label} · варианты для проверки")?;
            for id in list.as_array().ok_or("Нет кандидатов.")? {
                let key = id.as_str().ok_or("Нет пакета.")?;
                let group = &result["alternatives_on_qa_base"][key];
                let files = group["files"]
                    .as_array()
                    .ok_or("Нет состава.")?
                    .iter()
                    .map(|v| v.as_str().ok_or("Нет файла."))
                    .collect::<std::result::Result<Vec<_>, _>>()?;
                writeln!(
                    out,
                    "    {key} · {} байт · {}",
                    group["bytes"],
                    files.join(", ")
                )?;
            }
        }
        for item in plan["review"].as_array().ok_or("Нет пояснений.")? {
            writeln!(
                out,
                "  • {}",
                reason(item.as_str().ok_or("Неизвестное условие.")?)
            )?;
        }
    }
    let packages = result["packages"].as_object().ok_or("Нет списка.")?;
    if packages.is_empty() {
        return Ok(out);
    }
    writeln!(
        out,
        "\n{}",
        result["notice"].as_str().ok_or("Нет примечания.")?
    )?;
    for (id, p) in packages {
        let field = |key: &str| p[key].as_str().ok_or("Нет данных пакета.");
        writeln!(
            out,
            "{} {} · {} · {} байт · {}",
            id,
            field("version")?,
            field("architecture")?,
            p["bytes"],
            field("terms")?
        )?;
        writeln!(out, "  {}", field("url")?)?;
    }
    for source in result["origins"]
        .as_object()
        .ok_or("Нет источников.")?
        .values()
    {
        writeln!(
            out,
            "\n{} · {}",
            source["publisher"].as_str().ok_or("Нет издателя.")?,
            source["approval"].as_str().ok_or("Нет условий.")?
        )?;
        if let Some(terms) = source["terms_url"].as_str() {
            writeln!(out, "  {terms}")?;
        }
    }
    for item in result["consent"].as_array().ok_or("Нет условий.")? {
        writeln!(out, "• {}", item.as_str().ok_or("Нет условия.")?)?;
    }
    Ok(out)
}
