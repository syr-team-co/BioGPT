param(
    [string]$Workspace = 'D:\syrBioGPT',
    [string]$Api = 'http://localhost:5000'
)
$ErrorActionPreference = 'Stop'
$hasher = [Security.Cryptography.SHA256]::Create()
try { $watchKey = ([BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes([IO.Path]::GetFullPath($Workspace).ToLowerInvariant())))).Replace('-', '').Substring(0, 20) } finally { $hasher.Dispose() }
$mutex = [Threading.Mutex]::new($false, ('Local\BioGPT-FileWatch-' + $watchKey))
try { $ownsMutex = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
if (!$ownsMutex) { $mutex.Dispose(); exit 0 }
$filesRoot = [IO.Path]::GetFullPath((Join-Path $Workspace 'files')).TrimEnd('\')
$tokenPath = Join-Path $Workspace 'instance/file-watch-token'
if (!(Test-Path -LiteralPath $tokenPath)) { throw 'Configure the private file-watch token first.' }
$queue = [System.Collections.Concurrent.ConcurrentQueue[object]]::new()
$watcher = [IO.FileSystemWatcher]::new($filesRoot)
$watcher.IncludeSubdirectories = $true
$watcher.InternalBufferSize = 65536
$watcher.NotifyFilter = [IO.NotifyFilters]::FileName -bor [IO.NotifyFilters]::DirectoryName -bor [IO.NotifyFilters]::LastWrite -bor [IO.NotifyFilters]::Size
$subscriptions = @()
foreach ($kind in @('Changed', 'Created', 'Deleted', 'Renamed')) {
    $subscriptions += Register-ObjectEvent -InputObject $watcher -EventName $kind -MessageData $queue -Action {
        $event.MessageData.Enqueue($event.SourceEventArgs.FullPath)
        if ($event.SourceEventArgs -is [IO.RenamedEventArgs]) { $event.MessageData.Enqueue($event.SourceEventArgs.OldFullPath) }
    }
}
$subscriptions += Register-ObjectEvent -InputObject $watcher -EventName Error -MessageData $queue -Action { $event.MessageData.Enqueue('__resync__') }
$watcher.EnableRaisingEvents = $true
$pending = [Collections.Generic.HashSet[string]]::new()
$full = $true # Covers writes while this listener was stopped.
try {
    while ($true) {
        $null = Wait-Event -Timeout 1 # Wait for events, never scan project files.
        $entry = $null
        while ($queue.TryDequeue([ref]$entry)) {
            if ($entry -eq '__resync__') { $full = $true; continue }
            $absolute = [IO.Path]::GetFullPath([string]$entry)
            if (!$absolute.StartsWith($filesRoot + '\', [StringComparison]::OrdinalIgnoreCase)) { continue }
            $relative = $absolute.Substring($filesRoot.Length + 1).Replace('\', '/')
            $parts = $relative.Split('/')
            if (($parts.Length -gt 1 -and $parts[1] -eq 'studio') -or ($parts.Length -gt 2 -and $parts[1] -eq 'project_data' -and $parts[2] -eq 'studio')) { continue }
            if (($relative.Split('/') | Where-Object { $_.StartsWith('.') -or $_ -in @('task_card.json','contract.json','run.json','events.jsonl','node_modules','__pycache__') }).Count) { continue }
            $null = $pending.Add($relative)
        }
        if (!$full -and !$pending.Count) { continue }
        $batch = @($pending | Select-Object -First 200)
        $body = if ($full) { '{"paths":null}' } else { @{paths=$batch} | ConvertTo-Json -Compress }
        try {
            $token = [IO.File]::ReadAllText($tokenPath).Trim()
            $null = Invoke-RestMethod -Uri "$Api/api/files/watch-events" -Method Post -ContentType 'application/json' -Headers @{'X-File-Watch-Token'=$token} -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 10
            if ($full) { $pending.Clear() } else { foreach ($path in $batch) { $null = $pending.Remove($path) } }
            $full = $false
        } catch {
            # Keep the batch until acknowledged. Restart always requests recovery.
            Start-Sleep -Seconds 2
        }
    }
} finally {
    $watcher.Dispose()
    foreach ($subscription in $subscriptions) { Unregister-Event -SourceIdentifier $subscription.Name -ErrorAction SilentlyContinue }
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
