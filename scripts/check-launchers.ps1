# Parse every versioned Windows entry point without executing it.
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    $files = @(git -c core.quotepath=false ls-files -- '*.ps1' '*.psm1')
    if ($LASTEXITCODE -ne 0 -or $files.Count -eq 0) { throw 'No tracked PowerShell scripts found.' }
    foreach ($file in $files) {
        $tokens = $null
        $parseErrors = $null
        $path = (Resolve-Path -LiteralPath $file).ProviderPath
        [void][System.Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$parseErrors)
        if ($parseErrors.Count) {
            throw ($file + ' ' + ($parseErrors -join [Environment]::NewLine))
        }
    }
    Write-Output "Parsed $($files.Count) PowerShell files successfully"
} finally {
    Pop-Location
}
