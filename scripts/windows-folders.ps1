# Windows desktop companion for a local WSL2 Docker daemon. No listening socket.
# The queue contains only a random nonce. A folder can only come from a Windows
# dialog or a previous approval sealed to this Windows user and installation.
param(
    [Parameter(Mandatory=$true)][string]$Workspace,
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_.-]+$')][string]$Distribution,
    [ValidateSet('Prepare','Start','Listen')][string]$Mode = 'Start'
)
$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath($Workspace).TrimEnd('\')
if ($root -notmatch '^[A-Za-z]:\\') { throw 'BioGPT must be installed on a local Windows drive.' }
$spool = Join-Path $root 'instance\windows-picker'
$grants = Join-Path $spool 'approvals'
$pending = Join-Path $spool 'pending'
$ready = Join-Path $spool 'ready'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$sha = [Security.Cryptography.SHA256]::Create()
try { $entropy = $sha.ComputeHash($utf8.GetBytes($root.ToLowerInvariant() + '|' + $Distribution)) }
finally { $sha.Dispose() }
$key = [BitConverter]::ToString($entropy).Replace('-', '').Substring(0, 20)
$mountPath = Join-Path $root 'scripts\windows_folder_mount.py'
$mountHash = (Get-FileHash -LiteralPath $mountPath -Algorithm SHA256).Hash
$linuxScript = '/mnt/' + $root.Substring(0,1).ToLowerInvariant() + ($mountPath.Substring(2) -replace '\\','/')
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
Add-Type -AssemblyName System.Security

function Invoke-Mount([string]$Action, [hashtable]$Selection = @{}) {
    if ((Get-FileHash -LiteralPath $mountPath -Algorithm SHA256).Hash -ne $mountHash) {
        throw 'The mount helper changed. Restart BioGPT.'
    }
    # No shell or untrusted path arguments. Python isolated mode ignores user modules.
    $encoded = [Convert]::ToBase64String($utf8.GetBytes(($Selection | ConvertTo-Json -Compress)))
    $reply = $encoded | & $wsl --distribution $Distribution --user root --exec /usr/bin/python3 -I -B $linuxScript $Action
    if (!$reply) { throw 'WSL mount helper returned no status.' }
    return ($reply | ConvertFrom-Json)
}

function Check-DataFolder([string]$Path) {
    if ($Path -notmatch '^[A-Za-z]:\\.+') { return 'local_drive' }
    $drive = [IO.DriveInfo]::new($Path.Substring(0,1))
    if ($drive.DriveType -ne [IO.DriveType]::Fixed) { return 'local_drive' }
    $node = [IO.DirectoryInfo]::new($Path)
    while ($null -ne $node) {
        if (!$node.Exists) { return 'invalid_directory' }
        if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) { return 'reparse' }
        $node = $node.Parent
    }
    return ''
}

function Open-DataFolder {
    if ((Get-FileHash -LiteralPath $pickerExe -Algorithm SHA256).Hash -ne $pickerHash) { throw 'Picker changed' }
    $info = [Diagnostics.ProcessStartInfo]::new($pickerExe)
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $picker = [Diagnostics.Process]::Start($info)
    try {
        if (!$picker.WaitForExit(290000)) { $picker.Kill(); return @{status='cancelled'} }
        if ($picker.ExitCode -eq 2) { return @{status='cancelled'} }
        if ($picker.ExitCode -ne 0) { throw 'Could not show the Windows folder picker.' }
        $folder = $utf8.GetString([Convert]::FromBase64String($picker.StandardOutput.ReadToEnd()))
    } finally { $picker.Dispose() }
    $reason = Check-DataFolder $folder
    if ($reason) { return @{status='failed'; reason=$reason} }
    if (![IO.File]::Exists($pending) -or ([DateTime]::UtcNow - [IO.File]::GetLastWriteTimeUtc($pending)).TotalSeconds -gt 300) {
        return @{status='cancelled'}
    }
    $result = Invoke-Mount 'attach' @{folder=$folder}
    if ($result.error) { return @{status='failed'; reason=$result.error} }
    if ($result.identity -notmatch '^[a-f0-9]{64}$') { throw 'Bad mount receipt' }
    $approval = @{folder=$folder; identity=$result.identity; restore=$true} | ConvertTo-Json -Compress
    $sealed = [Security.Cryptography.ProtectedData]::Protect($utf8.GetBytes($approval), $entropy, 'CurrentUser')
    [IO.File]::WriteAllBytes((Join-Path $grants ($result.identity + '.bin')), $sealed)
    return @{status='ready'; name=$result.name}
}

if ($Mode -eq 'Prepare') {
    if (!(Invoke-Mount 'prepare').ready) { throw 'Could not prepare read-only Windows folder mounts.' }
    $null = [IO.Directory]::CreateDirectory($grants)
    foreach ($file in [IO.Directory]::EnumerateFiles($grants, '*.bin')) {
        try {
            if ([IO.FileInfo]::new($file).Length -gt 65536) { throw 'Invalid approval' }
            $plain = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($file), $entropy, 'CurrentUser')
            $grant = $utf8.GetString($plain) | ConvertFrom-Json
            if ((Check-DataFolder $grant.folder)) { throw 'Data unavailable' }
            $reply = Invoke-Mount 'attach' @{folder=$grant.folder; identity=$grant.identity; restore=$true}
            if ($reply.error) { throw 'Data changed' }
        } catch { Write-Warning 'A Windows folder could not be reconnected. Reopen it in Workspace.' }
    }
    return
}

if ($Mode -eq 'Start') {
    $argsList = @('-STA','-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"' + $PSCommandPath + '"'),
                  '-Workspace',('"' + $root + '"'),'-Distribution',$Distribution,'-Mode','Listen')
    Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $argsList -WindowStyle Hidden
    return
}

$mutex = [Threading.Mutex]::new($false, ('Local\BioGPT-FolderPicker-' + $key))
try { $ownsMutex = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
if (!$ownsMutex) { $mutex.Dispose(); return }
try {
    $null = [IO.Directory]::CreateDirectory($grants)
    $pickerSource = Join-Path $root 'scripts\BioGPTFolderPicker.cs'
    $pickerExe = Join-Path $spool ('BioGPTFolderPicker-' + [guid]::NewGuid().ToString('N') + '.exe')
    Add-Type -Path $pickerSource -OutputAssembly $pickerExe -OutputType WindowsApplication
    $pickerHash = (Get-FileHash -LiteralPath $pickerExe -Algorithm SHA256).Hash
    $last = [DateTime]::MinValue
    while ($true) {
        if (([DateTime]::UtcNow - $last).TotalSeconds -gt 6) {
            if ((Get-FileHash -LiteralPath $mountPath -Algorithm SHA256).Hash -ne $mountHash) { break }
            [IO.File]::WriteAllText($ready, '1', $utf8)
            $last = [DateTime]::UtcNow
        }
        Start-Sleep -Milliseconds 400
        if (![IO.File]::Exists($pending)) { continue }
        $age = ([DateTime]::UtcNow - [IO.File]::GetLastWriteTimeUtc($pending)).TotalSeconds
        if ($age -lt 0.1) { continue }
        $nonce = if ([IO.FileInfo]::new($pending).Length -eq 48) { [IO.File]::ReadAllText($pending) } else { '' }
        if ($nonce -notmatch '^[a-f0-9]{48}$' -or $age -gt 15) {
            [IO.File]::Delete($pending)
            continue
        }
        try { $reply = Open-DataFolder } catch { $reply = @{status='failed';reason='mount_failed'} }
        $receipt = Join-Path $spool ($nonce + '.json')
        [IO.File]::WriteAllText(($receipt + '.tmp'), ($reply | ConvertTo-Json -Compress), $utf8)
        [IO.File]::Move(($receipt + '.tmp'), $receipt)
        [IO.File]::Delete($pending)
        foreach ($old in [IO.Directory]::EnumerateFiles($spool, '*.json')) {
            if ([IO.Path]::GetFileName($old) -match '^[a-f0-9]{48}\.json$' -and
                ([DateTime]::UtcNow - [IO.File]::GetLastWriteTimeUtc($old)).TotalMinutes -gt 10) {
                [IO.File]::Delete($old)
            }
        }
    }
} finally {
    if ($pickerExe -and [IO.File]::Exists($pickerExe)) { [IO.File]::Delete($pickerExe) }
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
