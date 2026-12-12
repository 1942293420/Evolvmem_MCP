//go:build windows

package platform

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

var (
	modCrypt32              = syscall.NewLazyDLL("crypt32.dll")
	procCryptProtectData    = modCrypt32.NewProc("CryptProtectData")
	procCryptUnprotectData  = modCrypt32.NewProc("CryptUnprotectData")
	modAdvapi32             = syscall.NewLazyDLL("advapi32.dll")
	procCredReadW           = modAdvapi32.NewProc("CredReadW")
	procCredWriteW          = modAdvapi32.NewProc("CredWriteW")
	procCredDeleteW         = modAdvapi32.NewProc("CredDeleteW")
	procCredFree            = modAdvapi32.NewProc("CredFree")
	modKernel32             = syscall.NewLazyDLL("kernel32.dll")
	procLocalFree           = modKernel32.NewProc("LocalFree")
	procGetDiskFreeSpaceExW = modKernel32.NewProc("GetDiskFreeSpaceExW")
	procLockFileEx          = modKernel32.NewProc("LockFileEx")
	procUnlockFileEx        = modKernel32.NewProc("UnlockFileEx")
	procFreeConsole         = modKernel32.NewProc("FreeConsole")
	procSetConsoleOutputCP  = modKernel32.NewProc("SetConsoleOutputCP")
	procSetConsoleCP        = modKernel32.NewProc("SetConsoleCP")
)

const (
	cryptProtectUIForbidden = 0x01
	credTypeGeneric         = 1
	credPersistLocalMachine = 2
	lockfileFailImmediately = 0x01
	lockfileExclusiveLock   = 0x02
	createNoWindow          = 0x08000000
	createNewProcessGroup   = 0x00000200
)

type dataBlob struct {
	cbData uint32
	pbData *byte
}

type winCredential struct {
	Flags              uint32
	Type               uint32
	TargetName         *uint16
	Comment            *uint16
	LastWritten        syscall.Filetime
	CredentialBlobSize uint32
	CredentialBlob     *byte
	Persist            uint32
	AttributeCount     uint32
	Attributes         uintptr
	TargetAlias        *uint16
	UserName           *uint16
}

func makeBlob(b []byte) dataBlob {
	if len(b) == 0 {
		return dataBlob{}
	}
	return dataBlob{cbData: uint32(len(b)), pbData: &b[0]}
}

func ProtectBytes(plain []byte) ([]byte, error) {
	return ProtectBytesWithEntropy(plain, "evolvmem-codex-archive-v1")
}

func ProtectBytesWithEntropy(plain []byte, entropy string) ([]byte, error) {
	inBlob := makeBlob(plain)
	entBytes := []byte(entropy)
	entBlob := makeBlob(entBytes)
	var outBlob dataBlob
	r1, _, e1 := procCryptProtectData.Call(
		uintptr(unsafe.Pointer(&inBlob)),
		0,
		uintptr(unsafe.Pointer(&entBlob)),
		0,
		0,
		cryptProtectUIForbidden,
		uintptr(unsafe.Pointer(&outBlob)),
	)
	if r1 == 0 {
		return nil, fmt.Errorf("dpapi_protect_failed:%v", e1)
	}
	defer procLocalFree.Call(uintptr(unsafe.Pointer(outBlob.pbData)))
	res := make([]byte, outBlob.cbData)
	copy(res, unsafe.Slice(outBlob.pbData, outBlob.cbData))
	return res, nil
}

func UnprotectBytes(cipher []byte) ([]byte, error) {
	return UnprotectBytesWithEntropy(cipher, "evolvmem-codex-archive-v1")
}

func UnprotectBytesWithEntropy(cipher []byte, entropy string) ([]byte, error) {
	inBlob := makeBlob(cipher)
	entBytes := []byte(entropy)
	entBlob := makeBlob(entBytes)
	var outBlob dataBlob
	r1, _, e1 := procCryptUnprotectData.Call(
		uintptr(unsafe.Pointer(&inBlob)),
		0,
		uintptr(unsafe.Pointer(&entBlob)),
		0,
		0,
		cryptProtectUIForbidden,
		uintptr(unsafe.Pointer(&outBlob)),
	)
	if r1 == 0 {
		return nil, fmt.Errorf("dpapi_unprotect_failed:%v", e1)
	}
	defer procLocalFree.Call(uintptr(unsafe.Pointer(outBlob.pbData)))
	res := make([]byte, outBlob.cbData)
	copy(res, unsafe.Slice(outBlob.pbData, outBlob.cbData))
	return res, nil
}

func credTargetName(expectedUser string) string {
	u := strings.TrimSpace(expectedUser)
	if u == "" {
		u = "default"
	}
	return "EvolvMem:Token:" + u
}

func SaveToken(clientHome, expectedUser, token string) error {
	clean, err := ValidateToken(token)
	if err != nil {
		return err
	}
	targetPtr, _ := syscall.UTF16PtrFromString(credTargetName(expectedUser))
	userPtr, _ := syscall.UTF16PtrFromString(expectedUser)
	blob := []byte(clean)
	cred := winCredential{
		Type:               credTypeGeneric,
		TargetName:         targetPtr,
		CredentialBlobSize: uint32(len(blob)),
		CredentialBlob:     &blob[0],
		Persist:            credPersistLocalMachine,
		UserName:           userPtr,
	}
	r1, _, e1 := procCredWriteW.Call(uintptr(unsafe.Pointer(&cred)), 0)
	if r1 == 0 {
		// Fallback to DPAPI file in clientHome
		sealed, perr := ProtectBytes([]byte(clean))
		if perr != nil {
			return fmt.Errorf("save_token_failed:%v:%v", e1, perr)
		}
		return os.WriteFile(filepath.Join(clientHome, "token.dpapi"), sealed, 0o600)
	}
	return nil
}

func LoadToken(clientHome, expectedUser, envVarName string) (string, error) {
	targetPtr, _ := syscall.UTF16PtrFromString(credTargetName(expectedUser))
	var pCred uintptr
	r1, _, _ := procCredReadW.Call(uintptr(unsafe.Pointer(targetPtr)), credTypeGeneric, 0, uintptr(unsafe.Pointer(&pCred)))
	if r1 != 0 && pCred != 0 {
		defer procCredFree.Call(pCred)
		cred := (*winCredential)(unsafe.Pointer(pCred))
		if cred.CredentialBlob != nil && cred.CredentialBlobSize > 0 {
			raw := string(unsafe.Slice(cred.CredentialBlob, cred.CredentialBlobSize))
			if tok, err := ValidateToken(raw); err == nil {
				return tok, nil
			}
		}
	}
	if sealed, err := os.ReadFile(filepath.Join(clientHome, "token.dpapi")); err == nil {
		if plain, derr := UnprotectBytes(sealed); derr == nil {
			if tok, verr := ValidateToken(string(plain)); verr == nil {
				return tok, nil
			}
		}
	}
	// Migrate legacy env var (process or HKCU\Environment)
	if envVarName == "" {
		envVarName = "EVOLVMEM_TOKEN"
	}
	if envTok := strings.TrimSpace(os.Getenv(envVarName)); envTok != "" {
		if tok, err := ValidateToken(envTok); err == nil {
			_ = SaveToken(clientHome, expectedUser, tok)
			return tok, nil
		}
	}
	if regTok := readHKCUEnvVar(envVarName); regTok != "" {
		if tok, err := ValidateToken(regTok); err == nil {
			_ = SaveToken(clientHome, expectedUser, tok)
			return tok, nil
		}
	}
	return "", errors.New("missing_credential")
}

// DeleteToken deletes the stored Credential Manager entry and DPAPI token fallback file.
func DeleteToken(clientHome, expectedUser string) error {
	targetPtr, _ := syscall.UTF16PtrFromString(credTargetName(expectedUser))
	r1, _, e1 := procCredDeleteW.Call(uintptr(unsafe.Pointer(targetPtr)), credTypeGeneric, 0)
	var credErr error
	if r1 == 0 {
		if errno, ok := e1.(syscall.Errno); !ok || errno != 1168 {
			credErr = fmt.Errorf("cred_delete_failed:%v", e1)
		}
	}
	var dpapiErr error
	if clientHome != "" {
		if err := os.Remove(filepath.Join(clientHome, "token.dpapi")); err != nil && !os.IsNotExist(err) {
			dpapiErr = err
		}
	}
	if credErr != nil {
		return credErr
	}
	return dpapiErr
}

func readHKCUEnvVar(name string) string {
	cmd := exec.Command("reg.exe", "query", `HKCU\Environment`, "/v", name)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08000000, HideWindow: true}
	out, err := cmd.Output()
	if err != nil {
		return ""
	}
	for _, line := range strings.Split(string(out), "\n") {
		fields := strings.Fields(line)
		if len(fields) >= 3 && strings.EqualFold(fields[0], name) {
			return strings.TrimSpace(fields[len(fields)-1])
		}
	}
	return ""
}

func DiskFreeBytes(path string) (int64, error) {
	p, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return 0, err
	}
	var freeAvail, totalBytes, totalFree uint64
	r1, _, e1 := procGetDiskFreeSpaceExW.Call(
		uintptr(unsafe.Pointer(p)),
		uintptr(unsafe.Pointer(&freeAvail)),
		uintptr(unsafe.Pointer(&totalBytes)),
		uintptr(unsafe.Pointer(&totalFree)),
	)
	if r1 == 0 {
		return 0, e1
	}
	return int64(freeAvail), nil
}

func flockFile(path string, nonBlocking bool) (func(), error) {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, err
	}
	flags := uintptr(lockfileExclusiveLock)
	if nonBlocking {
		flags |= lockfileFailImmediately
	}
	var ov syscall.Overlapped
	r1, _, e1 := procLockFileEx.Call(f.Fd(), flags, 0, 1, 0, uintptr(unsafe.Pointer(&ov)))
	if r1 == 0 {
		_ = f.Close()
		return nil, e1
	}
	return func() {
		var uov syscall.Overlapped
		_, _, _ = procUnlockFileEx.Call(f.Fd(), 0, 1, 0, uintptr(unsafe.Pointer(&uov)))
		_ = f.Close()
	}, nil
}

func windowsAutostartConfig(clientHome, bootstrapExe string) (runVal, taskExe, taskArgs string) {
	_, err := os.Stat(filepath.Join(clientHome, "evolvmem-tray.exe"))
	return BuildWindowsAutostartSpec(clientHome, bootstrapExe, err == nil)
}

func installAutostartPSScript(clientHome, runVal, taskExe, taskArgs string) string {
	return fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
foreach ($oldName in @('EvolvMem Codex Sync')) {
    $t = Get-ScheduledTask -TaskName $oldName -ErrorAction SilentlyContinue
    if ($t) {
        try { Disable-ScheduledTask -InputObject $t | Out-Null } catch {}
        try { Stop-ScheduledTask -InputObject $t -ErrorAction SilentlyContinue } catch {}
    }
}
$runPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
if (-not (Test-Path $runPath)) { New-Item -Path $runPath -Force | Out-Null }
Set-ItemProperty -Path $runPath -Name 'EvolvMemAgent' -Value '%s' -Type String
$action = New-ScheduledTaskAction -Execute '%s' -Argument '%s' -WorkingDirectory '%s'
$minute = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'EvolvMem Agent Watchdog' -Action $action -Trigger @($minute, $logon) -Principal $principal -Settings $settings -Force | Out-Null
`, strings.ReplaceAll(runVal, "'", "''"), strings.ReplaceAll(taskExe, "'", "''"), strings.ReplaceAll(taskArgs, "'", "''"), strings.ReplaceAll(clientHome, "'", "''"))
}

func runHiddenPowerShellOutput(psScript string) (string, error) {
	encoded := EncodePowerShellUTF16LE(psScript)
	cmd := exec.Command("powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded)
	HideChildWindow(cmd)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return strings.TrimSpace(string(out)), fmt.Errorf("register_scheduled_task_failed:%v:%s", err, strings.TrimSpace(string(out)))
	}
	return strings.TrimSpace(string(out)), nil
}

func runHiddenPowerShell(psScript string) error {
	_, err := runHiddenPowerShellOutput(psScript)
	return err
}

// UninstallAutostart removes HKCU Run and Scheduled Task Watchdog entries registered for EvolvMem.
func UninstallAutostart(_clientHome string) error {
	ps := `$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$t = Get-ScheduledTask -TaskName 'EvolvMem Agent Watchdog' -ErrorAction SilentlyContinue
if ($t) {
    try { Stop-ScheduledTask -InputObject $t -ErrorAction SilentlyContinue } catch {}
    Unregister-ScheduledTask -TaskName 'EvolvMem Agent Watchdog' -Confirm:$false -ErrorAction SilentlyContinue
}
$old = Get-ScheduledTask -TaskName 'EvolvMem Codex Sync' -ErrorAction SilentlyContinue
if ($old) {
    try { Disable-ScheduledTask -InputObject $old | Out-Null } catch {}
    try { Stop-ScheduledTask -InputObject $old -ErrorAction SilentlyContinue } catch {}
}
$runPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
if (Test-Path $runPath) {
    $prop = Get-ItemProperty -Path $runPath -Name 'EvolvMemAgent' -ErrorAction SilentlyContinue
    if ($null -ne $prop) {
        Remove-ItemProperty -Path $runPath -Name 'EvolvMemAgent' -ErrorAction SilentlyContinue
    }
}
`
	return runHiddenPowerShell(ps)
}

// StopClientProcesses terminates tray and daemon processes running from clientHome while leaving mcp-proxy intact.
func StopClientProcesses(clientHome string) (int, error) {
	homeClean := filepath.Clean(strings.TrimSpace(clientHome))
	if homeClean == "" || homeClean == "." {
		return 0, nil
	}
	ps := fmt.Sprintf(`$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$homeDir = '%s'
$selfPid = %d
$parentPid = %d
$count = 0
$procs = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @('evolvmem-tray.exe','evolvmem-bootstrap.exe','evolvmem-agent.exe') -and
    $_.ProcessId -ne $PID -and $_.ProcessId -ne $selfPid -and $_.ProcessId -ne $parentPid
}
foreach ($p in $procs) {
    $cmd = [string]$p.CommandLine
    $exe = [string]$p.ExecutablePath
    $inHome = ($cmd.IndexOf($homeDir, [StringComparison]::OrdinalIgnoreCase) -ge 0) -or ($exe.IndexOf($homeDir, [StringComparison]::OrdinalIgnoreCase) -ge 0)
    if (-not $inHome) { continue }
    $isTarget = ($p.Name -ieq 'evolvmem-tray.exe') -or ($cmd -match '(?i)(?:^|\s)(?:run-daemon|daemon)(?:\s|$)')
    if (-not $isTarget) { continue }
    try {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
        $count++
    } catch {}
}
Write-Output $count
`, strings.ReplaceAll(homeClean, "'", "''"), os.Getpid(), os.Getppid())
	out, err := runHiddenPowerShellOutput(ps)
	if err != nil {
		return 0, err
	}
	lines := strings.Fields(out)
	if len(lines) == 0 {
		return 0, nil
	}
	n, perr := strconv.Atoi(lines[len(lines)-1])
	if perr != nil {
		return 0, nil
	}
	return n, nil
}

// ListMCPProxyProcesses returns running evolvmem-agent mcp-proxy processes with their agent name and version.
func ListMCPProxyProcesses() ([]MCPProxyProcess, error) {
	ps := `$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$rows = @(Get-CimInstance Win32_Process -Filter "Name = 'evolvmem-agent.exe'" | Where-Object {
    [string]$_.CommandLine -match 'mcp-proxy'
} | ForEach-Object {
    [PSCustomObject]@{ pid = [int]$_.ProcessId; command = [string]$_.CommandLine }
})
if ($rows.Count -eq 0) {
    Write-Output '[]'
} else {
    $rows | ConvertTo-Json -Compress
}
`
	out, err := runHiddenPowerShellOutput(ps)
	if err != nil {
		return nil, err
	}
	trimmed := strings.TrimSpace(out)
	if trimmed == "" || trimmed == "[]" {
		return nil, nil
	}
	var rawRows []struct {
		PID     int    `json:"pid"`
		Command string `json:"command"`
	}
	if strings.HasPrefix(trimmed, "{") {
		var single struct {
			PID     int    `json:"pid"`
			Command string `json:"command"`
		}
		if uerr := json.Unmarshal([]byte(trimmed), &single); uerr == nil {
			rawRows = append(rawRows, single)
		}
	} else {
		_ = json.Unmarshal([]byte(trimmed), &rawRows)
	}
	var procs []MCPProxyProcess
	for _, r := range rawRows {
		if ag, ver, ok := ParseMCPProxyCommandLine(r.Command); ok {
			procs = append(procs, MCPProxyProcess{
				PID:     r.PID,
				Agent:   ag,
				Version: ver,
				Command: r.Command,
			})
		}
	}
	return procs, nil
}

// InstallAutostart registers HKCU Run startup + per-user Scheduled Task Watchdog and disables old PS1 task.
func InstallAutostart(clientHome, bootstrapExe string) error {
	runVal, taskExe, taskArgs := windowsAutostartConfig(clientHome, bootstrapExe)
	return runHiddenPowerShell(installAutostartPSScript(clientHome, runVal, taskExe, taskArgs))
}

// EnsureAutostartSilent repairs legacy HKCU Run or Scheduled Task Watchdog entries if they do not match the expected silent spec.
func EnsureAutostartSilent(clientHome, bootstrapExe string) error {
	runVal, taskExe, taskArgs := windowsAutostartConfig(clientHome, bootstrapExe)
	checkAndInstall := fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$expectedExe = '%s'
$expectedArgs = '%s'
$expectedRun = '%s'
$t = Get-ScheduledTask -TaskName 'EvolvMem Agent Watchdog' -ErrorAction SilentlyContinue
$r = (Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'EvolvMemAgent' -ErrorAction SilentlyContinue).EvolvMemAgent
if ($t -and $t.State -ne 'Disabled' -and $t.Actions.Count -eq 1 -and ([string]$t.Actions[0].Execute -ieq $expectedExe) -and ([string]$t.Actions[0].Arguments -ceq $expectedArgs) -and ([string]$r -ceq $expectedRun)) {
    exit 0
}
%s
`, strings.ReplaceAll(taskExe, "'", "''"), strings.ReplaceAll(taskArgs, "'", "''"), strings.ReplaceAll(runVal, "'", "''"), installAutostartPSScript(clientHome, runVal, taskExe, taskArgs))
	return runHiddenPowerShell(checkAndInstall)
}

// DetachConsoleForDaemon detaches the background daemon from any inherited console unless EVOLVMEM_FOREGROUND=1.
func DetachConsoleForDaemon() {
	if strings.TrimSpace(os.Getenv("EVOLVMEM_FOREGROUND")) == "1" {
		return
	}
	_, _, _ = procFreeConsole.Call()
}

// SpawnBackgroundDaemon starts a background process hidden without blocking.
func SpawnBackgroundDaemon(exePath string, args ...string) error {
	cmd := exec.Command(exePath, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: createNoWindow | createNewProcessGroup, HideWindow: true}
	return cmd.Start()
}

func HideChildWindow(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: createNoWindow, HideWindow: true}
}

// EnableUTF8Console switches the Windows console code page to UTF-8 for readable Chinese prompts.
func EnableUTF8Console() {
	_, _, _ = procSetConsoleOutputCP.Call(65001)
	_, _, _ = procSetConsoleCP.Call(65001)
}

// EnsureTrayShortcuts creates Desktop and Start Menu shortcuts for the EvolvMem tray GUI window.
func EnsureTrayShortcuts(trayExe string) error {
	exe := filepath.Clean(strings.TrimSpace(trayExe))
	if exe == "" {
		return nil
	}
	if _, err := os.Stat(exe); err != nil {
		return err
	}
	escExe := strings.ReplaceAll(exe, "'", "''")
	escDir := strings.ReplaceAll(filepath.Dir(exe), "'", "''")
	ps := fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$wsh = New-Object -ComObject WScript.Shell
$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'EvolvMem 客户端.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'EvolvMem 客户端.lnk')
)
foreach ($p in $targets) {
    $sc = $wsh.CreateShortcut($p)
    $sc.TargetPath = '%s'
    if (!$sc.IconLocation -or $sc.IconLocation -match 'evolvmem-logo-v[0-9]+[.]ico,') {
        $sc.IconLocation = $sc.TargetPath + ',0'
    }
    $sc.Arguments = '--show'
    $sc.WorkingDirectory = '%s'
    $sc.Description = 'EvolvMem 客户端 · 连接与 Agent MCP 状态'
    $sc.Save()
}
`, escExe, escDir)
	return runHiddenPowerShell(ps)
}

// RefreshTrayShortcutIcons migrates links pointing at the retired fixed
// artwork without recreating deleted shortcuts or changing custom icons.
func RefreshTrayShortcutIcons(trayExe string) error {
	exe := filepath.Clean(trayExe)
	old := filepath.Join(filepath.Dir(exe), "evolvmem-logo-v3.ico")
	if _, err := os.Stat(old); err != nil {
		return nil
	}
	return runHiddenPowerShell(fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$exe = '%s'
$old = '%s'
$wsh = New-Object -ComObject WScript.Shell
foreach ($folder in @('Desktop','Programs')) {
    $p = Join-Path ([Environment]::GetFolderPath($folder)) 'EvolvMem 客户端.lnk'
    if (!(Test-Path -LiteralPath $p)) { continue }
    $sc = $wsh.CreateShortcut($p)
    if ($sc.TargetPath -eq $exe -and ($sc.IconLocation -split ',')[0] -eq $old) {
        $sc.IconLocation = $exe + ',0'
        $sc.Save()
    }
}`, strings.ReplaceAll(exe, "'", "''"), strings.ReplaceAll(old, "'", "''")))
}

// RemoveTrayShortcuts removes the Desktop and Start Menu shortcuts created for evolvmem-tray.exe.
func RemoveTrayShortcuts() error {
	ps := `$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) 'EvolvMem 客户端.lnk'),
    (Join-Path ([Environment]::GetFolderPath('Programs')) 'EvolvMem 客户端.lnk')
)
foreach ($p in $targets) {
    if (Test-Path $p) { Remove-Item -Force -ErrorAction SilentlyContinue $p }
}
`
	return runHiddenPowerShell(ps)
}

func WriteDiagnosticsHint(clientHome string, extra map[string]any) {
	raw, _ := json.Marshal(extra)
	_ = os.WriteFile(filepath.Join(clientHome, "platform-hint.json"), raw, 0o600)
}
