//go:build windows

package platform

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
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
	procCredFree            = modAdvapi32.NewProc("CredFree")
	modKernel32             = syscall.NewLazyDLL("kernel32.dll")
	procLocalFree           = modKernel32.NewProc("LocalFree")
	procGetDiskFreeSpaceExW = modKernel32.NewProc("GetDiskFreeSpaceExW")
	procLockFileEx          = modKernel32.NewProc("LockFileEx")
	procUnlockFileEx        = modKernel32.NewProc("UnlockFileEx")
	procFreeConsole         = modKernel32.NewProc("FreeConsole")
)

const (
	cryptProtectUIForbidden  = 0x01
	credTypeGeneric          = 1
	credPersistLocalMachine  = 2
	lockfileFailImmediately  = 0x01
	lockfileExclusiveLock    = 0x02
	createNoWindow           = 0x08000000
	createNewProcessGroup    = 0x00000200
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

func runHiddenPowerShell(psScript string) error {
	encoded := EncodePowerShellUTF16LE(psScript)
	cmd := exec.Command("powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded)
	HideChildWindow(cmd)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return fmt.Errorf("register_scheduled_task_failed:%v:%s", err, strings.TrimSpace(string(out)))
	}
	return nil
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

func WriteDiagnosticsHint(clientHome string, extra map[string]any) {
	raw, _ := json.Marshal(extra)
	_ = os.WriteFile(filepath.Join(clientHome, "platform-hint.json"), raw, 0o600)
}
