[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ClientPath
)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Run this test on Windows PowerShell 5.1.' }
$utf8 = New-Object Text.UTF8Encoding($false)
$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('evolvmem-autoupdate-test-' + [Guid]::NewGuid().ToString('N'))
$serverProc = $null

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

try {
    $clientHome = Join-Path $testRoot 'client'
    [void][IO.Directory]::CreateDirectory($clientHome)
    $installedPs1 = Join-Path $clientHome 'evolvmem-codex.ps1'
    $installedPy = Join-Path $clientHome 'decode-transcript.py'

    # Old local client content (valid PS1, different hash from server's new version)
    $oldContent = [IO.File]::ReadAllText($ClientPath, [Text.Encoding]::UTF8) + "`n# OLD_CLIENT_MARKER`n"
    [IO.File]::WriteAllText($installedPs1, $oldContent, $utf8)
    [IO.File]::WriteAllText($installedPy, "# old decoder`n", $utf8)

    # Server's new client content (valid ASCII PS1 + updated decoder)
    $newPs1Bytes = [IO.File]::ReadAllBytes($ClientPath)
    $newPyBytes = $utf8.GetBytes("# new decoder v2`n")

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zipPath = Join-Path $testRoot 'windows.zip'
    $fs = [IO.File]::Open($zipPath, [IO.FileMode]::CreateNew)
    $za = New-Object System.IO.Compression.ZipArchive($fs, [System.IO.Compression.ZipArchiveMode]::Create)
    foreach ($pair in @(
        @('evolvmem-windows-client/scripts/windows/evolvmem-codex.ps1', $newPs1Bytes),
        @('evolvmem-windows-client/scripts/windows/decode-transcript.py', $newPyBytes)
    )) {
        $e = $za.CreateEntry($pair[0])
        $s = $e.Open()
        try { $s.Write($pair[1], 0, $pair[1].Length) } finally { $s.Dispose() }
    }
    $za.Dispose(); $fs.Dispose()

    $sha = [Security.Cryptography.SHA256]::Create()
    $newPs1Sha = ([BitConverter]::ToString($sha.ComputeHash($newPs1Bytes))).Replace('-', '').ToLowerInvariant()
    $newPySha = ([BitConverter]::ToString($sha.ComputeHash($newPyBytes))).Replace('-', '').ToLowerInvariant()
    $sha.Dispose()

    $manifest = [ordered]@{
        schema_version = 1
        bundle_sha256 = $newPs1Sha
        zip_path = '/client/windows.zip'
        files = [ordered]@{
            'evolvmem-codex.ps1' = [ordered]@{ sha256 = $newPs1Sha; bytes = $newPs1Bytes.Length; zip_entry = 'evolvmem-windows-client/scripts/windows/evolvmem-codex.ps1' }
            'decode-transcript.py' = [ordered]@{ sha256 = $newPySha; bytes = $newPyBytes.Length; zip_entry = 'evolvmem-windows-client/scripts/windows/decode-transcript.py' }
        }
    }
    $manifestPath = Join-Path $testRoot 'manifest.json'
    [IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 10 -Compress), $utf8)

    # Start a tiny loopback Python HTTP server serving /client/windows/manifest.json & /client/windows.zip
    $portFile = Join-Path $testRoot 'port.txt'
    $srvScript = Join-Path $testRoot 'srv.py'
    @'
import http.server, pathlib, sys, threading
root = pathlib.Path(sys.argv[1])
port_file = pathlib.Path(sys.argv[2])
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.headers.get('Authorization') != 'Bearer test-auto-token':
            self.send_response(401); self.end_headers(); return
        if self.path == '/client/windows/manifest.json':
            b = (root / 'manifest.json').read_bytes()
            self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b); return
        if self.path == '/client/windows.zip':
            b = (root / 'windows.zip').read_bytes()
            self.send_response(200); self.send_header('Content-Type', 'application/zip'); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b); return
        if self.path == '/stop':
            self.send_response(200); self.end_headers()
            threading.Thread(target=self.server.shutdown, daemon=True).start(); return
        self.send_response(404); self.end_headers()
srv = http.server.HTTPServer(('127.0.0.1', 0), H)
port_file.write_text(str(srv.server_address[1]), encoding='ascii')
srv.serve_forever()
srv.server_close()
'@ | Set-Content -Path $srvScript -Encoding ASCII
    $serverProc = Start-Process python -ArgumentList @($srvScript, $testRoot, $portFile) -PassThru -NoNewWindow
    for ($i = 0; $i -lt 50 -and -not [IO.File]::Exists($portFile); $i++) { Start-Sleep -Milliseconds 100 }
    Assert-True ([IO.File]::Exists($portFile)) 'Test HTTP server did not start.'
    $port = ([IO.File]::ReadAllText($portFile)).Trim()

    $cfg = @{
        version = 1; url = ('http://127.0.0.1:' + $port + '/mcp'); token_env_var = 'EVOLVMEM_UNUSED'
        expected_user = 'tester'; device_id = 'dev-auto'; auto_update = $true
    }
    [IO.File]::WriteAllText((Join-Path $clientHome 'config.json'), ($cfg | ConvertTo-Json -Depth 5), $utf8)

    # Load functions from installed client without touching stdin
    $env:EVOLVMEM_CLIENT_HOME = $clientHome
    $raw = [IO.File]::ReadAllText($installedPs1, [Text.Encoding]::UTF8)
    $cut = $raw.LastIndexOf("`ntry {")
    $defs = [regex]::Replace($raw.Substring(0, $cut), '(?s)^.*?\$ErrorActionPreference\s*=\s*''Stop''', '$ErrorActionPreference = ''Stop''')
    $defs = $defs -replace '\[Console\]::InputEncoding\s*=[^\r\n]+', ''
    Invoke-Expression $defs
    $script:ActionToken = 'test-auto-token'

    $config = Get-Config
    $didUpdate1 = Sync-ClientSelfUpdate $config -Force
    Assert-True $didUpdate1 'Expected Sync-ClientSelfUpdate to update outdated local client.'
    Assert-True ((Get-FileSha256Hex $installedPs1) -ceq $newPs1Sha) 'Updated evolvmem-codex.ps1 SHA-256 mismatch.'
    Assert-True ((Get-FileSha256Hex $installedPy) -ceq $newPySha) 'Updated decode-transcript.py SHA-256 mismatch.'
    Assert-True ([IO.File]::Exists($installedPs1 + '.prev')) 'Expected .prev rollback backup to be written.'

    # Second run must see up_to_date and skip download
    $didUpdate2 = Sync-ClientSelfUpdate $config -Force
    Assert-True (-not $didUpdate2) 'Expected second run to be up_to_date.'
    $state = Read-JsonFile (Join-Path $clientHome 'auto-update-state.json')
    Assert-True ([string]$state.last_result -ceq 'up_to_date') 'Expected auto-update-state last_result=up_to_date.'

    # Verify tampered zip (hash mismatch) is rejected without touching local file
    $badManifest = Read-JsonFile $manifestPath
    $badManifest.files.'evolvmem-codex.ps1'.sha256 = ('0' * 64)
    [IO.File]::WriteAllText($manifestPath, ($badManifest | ConvertTo-Json -Depth 10 -Compress), $utf8)
    $threw = $false
    try { [void](Sync-ClientSelfUpdate $config -Force) } catch { $threw = $true }
    Assert-True $threw 'Expected SHA-256 mismatch to throw and reject update.'
    Assert-True ((Get-FileSha256Hex $installedPs1) -ceq $newPs1Sha) 'Local client must remain intact after rejected tampered update.'

    [ordered]@{
        passed = $true; powershell = $PSVersionTable.PSVersion.ToString()
        updated_files = $true; prev_backup = $true; up_to_date_skip = $true; tamper_rejected = $true
    } | ConvertTo-Json -Compress
}
finally {
    if ($port) { try { Invoke-WebRequest -UseBasicParsing -Uri ('http://127.0.0.1:' + $port + '/stop') -Headers @{ Authorization = 'Bearer test-auto-token' } -TimeoutSec 2 | Out-Null } catch { } }
    if ($null -ne $serverProc -and -not $serverProc.HasExited) { try { [void]$serverProc.WaitForExit(3000); if (-not $serverProc.HasExited) { $serverProc.Kill() } } catch { } }
    if ([IO.Directory]::Exists($testRoot)) { try { [IO.Directory]::Delete($testRoot, $true) } catch { Start-Sleep -Milliseconds 300; try { [IO.Directory]::Delete($testRoot, $true) } catch { } } }
}
