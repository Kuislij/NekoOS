# Parse every versioned Windows entry point without executing it.
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $files = @(git -c core.quotepath=false ls-files -- '*.ps1' '*.psm1')
    if ($LASTEXITCODE -ne 0 -or $files.Count -eq 0) { throw 'No tracked PowerShell scripts found.' }
    # Windows PowerShell 5.1 assumes the system ANSI code page for BOM-less
    # files. PowerShell 7 fixtures use UTF-8 paths, quotes and text as test data.
    $utf8 = [Text.UTF8Encoding]::new($false, $true)
    foreach ($file in $files) {
        $tokens = $null
        $parseErrors = $null
        $path = (Resolve-Path -LiteralPath $file).ProviderPath
        $source = [IO.File]::ReadAllText($path, $utf8)
        [void][System.Management.Automation.Language.Parser]::ParseInput($source, $path, [ref]$tokens, [ref]$parseErrors)
        if ($parseErrors.Count) {
            throw ($file + ' ' + ($parseErrors -join [Environment]::NewLine))
        }
    }
    Write-Output "Parsed $($files.Count) PowerShell files successfully"
} finally {
    Pop-Location
}
