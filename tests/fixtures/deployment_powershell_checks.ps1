param([ValidateSet('start', 'build', 'busy', 'initialize', 'health')][string]$Scenario = 'start')
$ErrorActionPreference = 'Stop'
$repository = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$fixtureRoot = Join-Path ([IO.Path]::GetTempPath()) ('biogpt-startup-qa-' + [Guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path (Join-Path $fixtureRoot 'scripts')
Copy-Item -LiteralPath (Join-Path $repository 'start.ps1') -Destination (Join-Path $fixtureRoot 'start.ps1')
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'deployment_watch_stub.ps1') -Destination (Join-Path $fixtureRoot 'scripts/start-file-watch.ps1')
$global:DeploymentFixtureCalls = New-Object 'System.Collections.Generic.List[object]'
$global:DeploymentFixtureScenario = $Scenario
function global:docker {
  $values = @($args)
  $global:DeploymentFixtureCalls.Add($values)
  $global:LASTEXITCODE = 0
  if ($values[0] -eq 'info') { 'Fixture Docker'; return }
  if ($values -contains '--help') { '--wait --wait-timeout'; return }
  if ($values -contains 'version') { 'Fixture Compose'; return }
  if ($values -contains 'config') {
    '{"services":{"backend":{"image":"fixture-app:local","environment":{"BIOLAB_WORKER_BASE_IMAGE":"fixture-worker:local"},"ports":[{"target":5000,"published":"5000"}]},"frontend":{"image":"fixture-web:local"}}}'
    return
  }
  if ($values -contains 'ps') { if ($global:DeploymentFixtureScenario -eq 'busy') { 'fixture-container' }; return }
  if (($values -contains 'idle') -and $global:DeploymentFixtureScenario -eq 'busy') { $global:LASTEXITCODE = 1; return }
  if (($values -contains 'initialize') -and $global:DeploymentFixtureScenario -eq 'initialize') { $global:LASTEXITCODE = 1; return }
  if (($values -contains 'up') -and ($values -contains 'frontend') -and $global:DeploymentFixtureScenario -eq 'health') { $global:LASTEXITCODE = 1; return }
  if ($values -contains 'port') { '0.0.0.0:3000'; return }
}
try {
  $failed = $false
  try { & (Join-Path $fixtureRoot 'start.ps1') -Build:($Scenario -eq 'build') }
  catch { $failed = $true; Write-Output ('Fixture caught: ' + $_.Exception.Message) }
  $expectedFailure = $Scenario -in @('busy', 'initialize', 'health')
  if ($failed -ne $expectedFailure) { throw "Unexpected outcome: $Scenario, failure=$failed" }
  if (@($global:DeploymentFixtureCalls | Where-Object { $_ -contains 'down' -or $_ -contains '--remove-orphans' }).Count) { throw 'Unsafe Docker action' }
  $upCalls = @($global:DeploymentFixtureCalls | Where-Object { $_ -contains 'up' -and $_ -notcontains '--help' -and $_ -contains 'frontend' })
  if ($Scenario -in @('busy','initialize') -and $upCalls.Count) { throw 'Started app after failure' }
  if ($Scenario -eq 'build' -and -not @($upCalls | Where-Object { $_ -contains '--force-recreate' }).Count) { throw 'Upgrade did not reload app' }
  if ($Scenario -eq 'start' -and -not $upCalls.Count) { throw 'App not started' }
  Write-Output "PowerShell deployment check passed: $Scenario"
}
finally {
  $resolvedFixture = [IO.Path]::GetFullPath($fixtureRoot)
  $ownedPrefix = Join-Path ([IO.Path]::GetFullPath([IO.Path]::GetTempPath())) 'biogpt-startup-qa-'
  if (-not $resolvedFixture.StartsWith($ownedPrefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe test cleanup target' }
  Remove-Item -LiteralPath $resolvedFixture -Recurse -Force
}
