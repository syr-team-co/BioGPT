# Opt-in desktop integration test. Uses a running WSL Docker engine, a unique
# directory, private random ports and a disposable Docker Compose project.
# No changes to WSL configuration, user's desktop, default model or personal data.
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[a-zA-Z0-9_.-]{1,80}$')][string]$Distro,
    [string]$Setup = (Join-Path $PSScriptRoot '..\..\release\windows\BioGPT-Setup.exe'),
    [switch]$ColdRestart
)
$ErrorActionPreference = 'Stop'
$Setup = (Resolve-Path -LiteralPath $Setup).Path
if ($Distro -match '^(docker-desktop|desktop-linux|new-ubuntu|biogpt-)') { throw 'Use a regular WSL distro' }
$expected = (Get-Content -Raw -LiteralPath ($Setup + '.sha256')).Split(' ')[0]
if ((Get-FileHash -LiteralPath $Setup -Algorithm SHA256).Hash -ne $expected) { throw 'Setup checksum mismatch' }
& $Setup --verify | Out-String
if ($LASTEXITCODE -ne 0) { throw 'Setup payload verification failed' }
$base = Join-Path ([IO.Path]::GetTempPath()) ('BioGPT-QA-' + [guid]::NewGuid().ToString('N').Substring(0,12))
$null = New-Item -ItemType Directory -Path $base
$installDir = Join-Path $base 'BioGPT'
Write-Host "Disposable test folder: $base"
$timer = [Diagnostics.Stopwatch]::StartNew()
& $Setup --smoke $base $Distro | Out-String
if ($LASTEXITCODE -ne 0) { throw 'Fresh installation failed. Test folder retained.' }
Write-Host ('Fresh installation: {0:N2}s' -f $timer.Elapsed.TotalSeconds)

$app = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $installDir 'BioGPT.install.json') | ConvertFrom-Json
if ($app.Linked -or !$app.Sandbox -or $app.Private -or $app.Root -ne (Join-Path $installDir 'App') -or
    $app.EngineName -ne $Distro -or $app.Project -notmatch '^biogpt-[a-f0-9]{16}$') {
    throw 'Not a disposable installation'
}
$project = $app.Project
$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $base 'BioGPT.lnk'))
if ($link.TargetPath -ne (Join-Path $installDir 'BioGPT.exe') -or $link.Arguments -or
    $link.WorkingDirectory -ne $installDir) { throw 'Invalid shell shortcut' }

function Test-Serving {
    $url = 'http://127.0.0.1:' + $app.Web
    $check = Invoke-RestMethod -Uri "$url/api/healthz" -TimeoutSec 8
    if ($check.data.status -ne 'ok' -or !$check.data.biolab_task_runner.runner_healthy) {
        throw 'Backend or task runner unavailable'
    }
    $page = Invoke-WebRequest -UseBasicParsing -Uri "$url/workerspace" -TimeoutSec 8
    if ($page.StatusCode -ne 200 -or $page.Content -notmatch 'src="(/assets/[\w.-]+\.js)"') {
        throw 'Unexpected frontend'
    }
    $js = Invoke-WebRequest -UseBasicParsing -Uri ($url + $Matches[1]) -TimeoutSec 12
    if ($js.StatusCode -ne 200 -or $js.Headers['Content-Type'] -notmatch 'javascript') {
        throw 'Missing application script'
    }
    if ((Invoke-WebRequest -UseBasicParsing -Uri "$url/studio" -TimeoutSec 8).StatusCode -ne 200) {
        throw 'Missing Studio'
    }
}

function Get-VerifiedContainers {
    $wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
    $target = '/mnt/' + $app.Root.Substring(0,1).ToLowerInvariant() + ($app.Root.Substring(2) -replace '\\','/')
    $names = @('frontend','biolab-runner','backend','redis','mapcore-db') | ForEach-Object { "$project-$_-1" }
    $lines = & $wsl -d $Distro --exec /usr/bin/docker --host unix:///var/run/docker.sock inspect $names
    if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect isolated services' }
    $containers = ($lines -join "`n") | ConvertFrom-Json
    if ($containers.Count -ne 5) { throw 'Unexpected service count' }
    foreach ($item in $containers) {
        if (($item.Id -notmatch '^[0-9a-f]{64}$') -or ($names -notcontains $item.Name.TrimStart('/')) -or
            ($item.Config.Labels.'com.docker.compose.project' -ne $project) -or
            ($item.Config.Labels.'com.docker.compose.project.working_dir' -ne $target) -or
            ($item.State.Health.Status -ne 'healthy')) { throw 'Container ownership or health check failed' }
        $item.Id
    }
}

Test-Serving
$ids = @(Get-VerifiedContainers)
$proof = Join-Path $app.Root 'files\installer-persistence-check.txt'
$null = New-Item -ItemType File -Path $proof -Value $project
function Test-Launch {
    $timer.Restart()
    & $link.TargetPath --no-browser | Out-String
    if ($LASTEXITCODE -ne 0) { throw 'Could not reopen via desktop launcher' }
    Write-Host ('Launch: {0:N2}s' -f $timer.Elapsed.TotalSeconds)
    Test-Serving
    $next = @(Get-VerifiedContainers)
    if ((Compare-Object $ids $next) -or (Get-Content -Raw -LiteralPath $proof) -ne $project) {
        throw 'Container or test data changed'
    }
}
Test-Launch
if ($ColdRestart) {
    # Only the full IDs created and checked above. Never stop by prefix or
    # guessed project name; never remove any Docker data.
    & (Join-Path $env:SystemRoot 'System32\wsl.exe') -d $Distro --exec /usr/bin/docker --host unix:///var/run/docker.sock stop -t 40 $ids
    if ($LASTEXITCODE -ne 0) { throw 'Test stop failed' }
    Test-Launch
}
Write-Host "PASS: $project (disposable instance retained at $base)"
