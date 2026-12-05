param([switch]$Detached, [switch]$Attach)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'deploy.ps1') -Detached:$Detached -Attach:$Attach
