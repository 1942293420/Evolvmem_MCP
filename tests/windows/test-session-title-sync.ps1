[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ClientPath,
    [string]$TestRoot,
    [switch]$WorkerProbe
)

$ErrorActionPreference = 'Stop'
$utf8 = New-Object Text.UTF8Encoding($false)

if ($WorkerProbe) {
    $env:EVOLVMEM_CLIENT_HOME = Join-Path $TestRoot 'client'
    [Console]::SetIn((New-Object IO.StringReader('{}')))
    . $ClientPath -Action snapshot
    function Invoke-McpTool($Config, [string]$Name, $Arguments, [string]$RpcId = '') {
        $logPath = Join-Path $TestRoot 'mcp-calls.jsonl'
        $entry = [ordered]@{ name = $Name; rpc_id = $RpcId; arguments = $Arguments } | ConvertTo-Json -Depth 10 -Compress
        [IO.File]::AppendAllText($logPath, $entry + "`n", $utf8)
        if ($Name -ceq 'session_archive_upload') {
            $bytes = [Convert]::FromBase64String($Arguments.content_b64)
            $order = if ($Arguments.Contains('source_order')) { [int64]$Arguments.source_order } else { $null }
            $declared = $Arguments.Contains('current_sha256') -and ([string]$Arguments.current_sha256 -ceq [string]$Arguments.sha256)
            return [pscustomobject]@{
                status = 'archived'; next_offset = $bytes.Length; source_sha256 = $Arguments.sha256
                source_order = $order; current = $declared; archive_id = 'isolated'; extraction_status = 'pending'
            }
        }
        if ($Name -ceq 'session_archive_title_sync') {
            if ([IO.File]::Exists((Join-Path $TestRoot 'reject-title-sync'))) {
                throw (New-ClientError 'remote_request_failed' 'Simulated older server without title sync')
            }
            $items = @($Arguments.titles)
            return [pscustomobject]@{ ok = $true; received = $items.Count; saved = $items.Count; updated_blocks = $items.Count }
        }
        throw ('Unexpected MCP call: ' + $Name)
    }
    Invoke-Worker (Get-Config)
    exit 0
}

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Run-Worker {
    $text = @(& powershell.exe -NoLogo -NoProfile -NonInteractive -InputFormat None -ExecutionPolicy Bypass -File $PSCommandPath -ClientPath $ClientPath -TestRoot $TestRoot -WorkerProbe)
    Assert-True ($LASTEXITCODE -eq 0) 'The worker probe process failed.'
    return ($text[-1] | ConvertFrom-Json)
}

function Read-McpCalls {
    $logPath = Join-Path $TestRoot 'mcp-calls.jsonl'
    if (-not [IO.File]::Exists($logPath)) { return @() }
    $lines = [IO.File]::ReadAllLines($logPath, $utf8) | Where-Object { $_.Trim() }
    return @($lines | ForEach-Object { $_ | ConvertFrom-Json })
}

if ($env:OS -ne 'Windows_NT') { throw 'Run this test on Windows PowerShell 5.1.' }
$TestRoot = Join-Path ([IO.Path]::GetTempPath()) ('evolvmem-title-sync-test-' + [Guid]::NewGuid().ToString('N'))
try {
    $client = Join-Path $TestRoot 'client'
    $codex = Join-Path $TestRoot 'codex'
    $sessions = Join-Path $codex 'sessions'
    [void][IO.Directory]::CreateDirectory($client)
    [void][IO.Directory]::CreateDirectory($sessions)

    $titleCategory = ([string][char]0x54c1) + [char]0x7c7b + [char]0x5171 + [char]0x6027
    $titleSku = 'msku-->sku'
    $titleParams = ([string][char]0x5546) + [char]0x54c1 + [char]0x53c2 + [char]0x6570 + [char]0x5b57 + [char]0x6bb5
    $workspace = Join-Path $TestRoot 'eva-workspace'
    $projects = @{}; $projects[$workspace] = 'eva-platform'
    $config = @{
        version = 1; url = 'http://127.0.0.1:1/mcp'; token_env_var = 'EVOLVMEM_UNUSED'
        expected_user = 'isolated'; device_id = 'win-test-dev'; projects = $projects
        codex_root = $codex; capture_since_utc = [DateTime]::UtcNow.AddMinutes(-1).ToString('o')
    }
    [IO.File]::WriteAllText((Join-Path $client 'config.json'), ($config | ConvertTo-Json -Depth 5), $utf8)

    # 1. Create a Codex session with a custom title in session_index.jsonl
    $header = @{ type = 'session_meta'; payload = @{ id = 'sess-1'; cwd = $workspace } } | ConvertTo-Json -Depth 5 -Compress
    $msg = @{ type = 'event_msg'; payload = @{ type = 'user_message'; message = 'very long first prompt sentence that should not be the title' } } | ConvertTo-Json -Depth 5 -Compress
    [IO.File]::WriteAllText((Join-Path $sessions 'rollout-sess-1.jsonl'), $header + "`n" + $msg + "`n", $utf8)

    $indexPath = Join-Path $codex 'session_index.jsonl'
    $idxLines = @(
        (@{ id = 'sess-1'; thread_name = 'old name'; updated_at = '2026-11-26T08:00:00Z' } | ConvertTo-Json -Compress)
        (@{ id = 'sess-1'; thread_name = $titleCategory; updated_at = '2026-11-26T08:05:00Z' } | ConvertTo-Json -Compress)
        (@{ id = 'sess-guardian'; thread_name = 'Guardian review'; updated_at = '2026-11-26T08:06:00Z' } | ConvertTo-Json -Compress)
    )
    [IO.File]::WriteAllText($indexPath, ($idxLines -join "`n") + "`n", $utf8)

    $r1 = Run-Worker
    Assert-True ($r1.worker_status -eq 'idle' -and $r1.acknowledged_versions -eq 1) 'First worker run failed.'
    $calls1 = @(Read-McpCalls)
    Assert-True ($calls1.Count -eq 1 -and $calls1[0].name -ceq 'session_archive_upload') 'Expected only upload when title was already sent with current archive.'
    Assert-True ([string]$calls1[0].arguments.session_title -ceq $titleCategory) ('Upload session_title mismatch: ' + [string]$calls1[0].arguments.session_title)

    # 2. Rename sess-1 in session_index.jsonl WITHOUT touching transcript file -> must sync via session_archive_title_sync
    [IO.File]::Delete((Join-Path $TestRoot 'mcp-calls.jsonl'))
    Start-Sleep -Milliseconds 50
    [IO.File]::AppendAllText($indexPath, ((@{ id = 'sess-1'; thread_name = $titleSku; updated_at = '2026-11-26T09:00:00Z' } | ConvertTo-Json -Compress) + "`n"), $utf8)

    # First simulate older server rejecting title sync: worker must stay idle and retry later
    $rejectFlag = Join-Path $TestRoot 'reject-title-sync'
    [IO.File]::WriteAllText($rejectFlag, '1', $utf8)
    $r2 = Run-Worker
    Assert-True ($r2.worker_status -eq 'idle') 'Worker should remain healthy when older server rejects title sync.'
    [IO.File]::Delete($rejectFlag)

    # Now server accepts title sync: single-item titles must still serialize as a JSON array
    [IO.File]::Delete((Join-Path $TestRoot 'mcp-calls.jsonl'))
    $r3 = Run-Worker
    Assert-True ($r3.worker_status -eq 'idle') 'Worker failed during title sync retry.'
    $rawLog3 = [IO.File]::ReadAllText((Join-Path $TestRoot 'mcp-calls.jsonl'), $utf8).Trim()
    Assert-True ($rawLog3.Contains('"titles":[{')) ('Single-item titles must be serialized as a JSON array: ' + $rawLog3)
    $calls3 = @(Read-McpCalls)
    Assert-True ($calls3.Count -eq 1 -and $calls3[0].name -ceq 'session_archive_title_sync') 'Expected exactly one session_archive_title_sync call.'
    Assert-True ([string]$calls3[0].arguments.titles[0].session_id -ceq 'sess-1') 'Synced session_id mismatch.'
    Assert-True ([string]$calls3[0].arguments.titles[0].title -ceq $titleSku) 'Synced renamed title mismatch.'

    # 3. Unchanged session_index.jsonl -> fast-path skips with 0 MCP calls
    [IO.File]::Delete((Join-Path $TestRoot 'mcp-calls.jsonl'))
    $r4 = Run-Worker
    Assert-True ($r4.worker_status -eq 'idle') 'Fast-path worker run failed.'
    $calls4 = @(Read-McpCalls)
    Assert-True ($calls4.Count -eq 0) ('Expected 0 MCP calls when session_index.jsonl is unchanged, got ' + $calls4.Count)

    # 4. Add an existing historical session title (Chinese) to session_index.jsonl -> syncs only the new diff
    Start-Sleep -Milliseconds 50
    [IO.File]::AppendAllText($indexPath, ((@{ id = 'sess-existing-2'; thread_name = $titleParams; updated_at = '2026-11-26T09:10:00Z' } | ConvertTo-Json -Compress) + "`n"), $utf8)
    $r5 = Run-Worker
    $calls5 = @(Read-McpCalls)
    Assert-True ($calls5.Count -eq 1 -and $calls5[0].name -ceq 'session_archive_title_sync') 'Expected one diff title sync call.'
    Assert-True (@($calls5[0].arguments.titles).Count -eq 1) 'Expected only the newly added diff title to be sent.'
    Assert-True ([string]$calls5[0].arguments.titles[0].title -ceq $titleParams) 'Chinese title diff mismatch.'

    [ordered]@{
        passed = $true; powershell = $PSVersionTable.PSVersion.ToString()
        upload_carries_title = $true; post_upload_rename_sync = $true
        single_item_json_array = $true; older_server_fallback = $true; unchanged_fast_path = $true
    } | ConvertTo-Json -Compress
}
finally {
    if ([IO.Directory]::Exists($TestRoot)) { [IO.Directory]::Delete($TestRoot, $true) }
}
