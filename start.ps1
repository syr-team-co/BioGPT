param([switch]$Detached, [switch]$Build, [switch]$Attach)
$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
function Invoke-Docker {
  param([string[]]$DockerArguments, [switch]$Capture)
  if ($Capture) {
    $output = & docker @DockerArguments
    if ($LASTEXITCODE -ne 0) { throw 'Docker check failed. Review the preceding error; no data was reset.' }
    return ($output | Out-String).Trim()
  }
  & docker @DockerArguments
  if ($LASTEXITCODE -ne 0) { throw 'Deployment stopped. Review the preceding error; no data was reset.' }
}
Push-Location $ProjectRoot
try {
  if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Install and start Docker Desktop with Compose first (or run ./start.sh inside WSL).'
  }
  $null = Invoke-Docker -DockerArguments @('info') -Capture
  $null = Invoke-Docker -DockerArguments @('compose', 'version') -Capture
  $helpText = Invoke-Docker -DockerArguments @('compose', 'up', '--help') -Capture
  if ($helpText -notmatch '--wait-timeout') { throw 'Upgrade Docker Compose: up --wait and --wait-timeout are required.' }
  $bootstrapImage = if ($env:BIOGPT_BOOTSTRAP_IMAGE) { $env:BIOGPT_BOOTSTRAP_IMAGE } else { 'python:3.11-slim' }
  Invoke-Docker -DockerArguments @('run', '--rm', '--network', 'none', '-v', "${ProjectRoot}:/bootstrap", '-w', '/bootstrap',
    $bootstrapImage, 'python', 'scripts/deployment_bootstrap.py', 'configure')
  $script:ComposeArguments = @('compose', '--env-file', '.env', '--env-file', 'instance/mapcore/deploy.env',
    '-f', 'docker-compose.yml', '-f', 'docker-compose.mapcore.yml')
  function Invoke-Compose {
    param([string[]]$ComposeCommand, [switch]$Capture)
    Invoke-Docker -DockerArguments ($script:ComposeArguments + $ComposeCommand) -Capture:$Capture
  }
  function Assert-DeploymentIdle {
    foreach ($service in @('backend', 'biolab-runner')) {
      $running = Invoke-Compose -ComposeCommand @('ps', '--status', 'running', '-q', $service) -Capture
      if ($running) {
        Invoke-Compose -ComposeCommand @('exec', '-T', $service, 'python', 'scripts/deployment_bootstrap.py', 'idle')
        return
      }
    }
  }
  Assert-DeploymentIdle
  $resolvedCompose = (Invoke-Compose -ComposeCommand @('config', '--format', 'json') -Capture) | ConvertFrom-Json
  $backendImage = $resolvedCompose.services.backend.image
  $frontendImage = $resolvedCompose.services.frontend.image
  $baseImage = $resolvedCompose.services.backend.environment.BIOLAB_WORKER_BASE_IMAGE
  & docker image inspect $backendImage *> $null
  $backendExists = ($LASTEXITCODE -eq 0)
  & docker image inspect $frontendImage *> $null
  $frontendExists = ($LASTEXITCODE -eq 0)
  if ($Build -or -not $backendExists -or -not $frontendExists) {
    Invoke-Compose -ComposeCommand @('build', 'backend', 'frontend')
  }
  & docker image inspect $baseImage *> $null
  if ($Build -or $LASTEXITCODE -ne 0) {
    Invoke-Docker -DockerArguments @('build', '-f', 'Dockerfile', '--build-arg', "BACKEND_IMAGE=$backendImage", '-t', $baseImage, '.')
  }
  Assert-DeploymentIdle
  Invoke-Compose -ComposeCommand @('up', '-d', '--wait', '--wait-timeout', '180', 'mapcore-db', 'redis')
  Invoke-Compose -ComposeCommand @('run', '--rm', '--no-deps', '-T', 'backend', 'python', 'scripts/deployment_bootstrap.py', 'initialize')
  Assert-DeploymentIdle
  $upArguments = @('up', '-d', '--no-deps', '--wait', '--wait-timeout', '180')
  if ($Build) { $upArguments += '--force-recreate' }
  Invoke-Compose -ComposeCommand ($upArguments + @('backend', 'biolab-runner', 'frontend'))
  $apiPort = ($resolvedCompose.services.backend.ports | Where-Object { $_.target -eq 5000 } | Select-Object -First 1).published
  & (Join-Path $ProjectRoot 'scripts/start-file-watch.ps1') -Workspace $ProjectRoot -Api "http://localhost:$apiPort"
  Write-Host 'BioGPT is healthy. Open the frontend port shown below; configure your model in Settings.'
  Invoke-Compose -ComposeCommand @('port', 'frontend', '80')
  Write-Host 'Existing project files, model settings and Specialist snapshots were preserved.'
  if ($Attach) { Invoke-Compose -ComposeCommand @('logs', '-f', 'backend', 'biolab-runner', 'frontend') }
}
finally { Pop-Location }
