param([string]$Workspace = (Split-Path $PSScriptRoot -Parent), [string]$Api = 'http://localhost:5000')
$ErrorActionPreference = 'Stop'
$resolvedWorkspace = [IO.Path]::GetFullPath($Workspace)
$tokenPath = Join-Path $resolvedWorkspace 'instance/file-watch-token'
if (!(Test-Path -LiteralPath $tokenPath)) {
    $null = New-Item -ItemType Directory -Force -Path (Split-Path $tokenPath -Parent)
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $stream = [IO.File]::Open($tokenPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $encoded = [Text.Encoding]::UTF8.GetBytes([Convert]::ToBase64String($bytes))
        $stream.Write($encoded, 0, $encoded.Length)
    } finally { $stream.Dispose() }
}
$scriptPath = Join-Path $resolvedWorkspace 'scripts/watch-project-files.ps1'
Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $scriptPath + '"'), '-Workspace', ('"' + $resolvedWorkspace + '"'), '-Api', ('"' + $Api + '"'))
Write-Output 'Windows file notifications started (singleton); credentials not displayed.'
