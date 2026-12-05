param([switch]$Detached, [switch]$Attach)
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'start.ps1') -Build -Detached:$Detached -Attach:$Attach
