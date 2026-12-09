package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"evolvmem/agent/internal/collector"
	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/hooks"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
	"evolvmem/agent/internal/updater"
)

var Version = "2.0.0-agent.dev"

type agentStatusSnapshot struct {
	SchemaVersion int      `json:"schema_version"`
	ClientKind    string   `json:"client_kind"`
	Version       string   `json:"version"`
	Channel       string   `json:"channel"`
	Health        string   `json:"health"`
	Paused        bool     `json:"paused"`
	HooksStatus   string   `json:"hooks_status"`
	LastSyncOKUTC string   `json:"last_sync_ok_utc"`
	LastHeartbeat string   `json:"last_heartbeat_utc"`
	Discovered    int      `json:"discovered_sessions"`
	PendingFailed int      `json:"pending_failed_versions"`
	Errors        []string `json:"error_codes"`
	WebURL        string   `json:"web_url"`
	UpdatedUTC    string   `json:"updated_utc"`
}

func main() {
	if len(os.Args) < 2 {
		if runtime.GOOS == "windows" {
			os.Exit(runEnrollCLI(config.ClientHome(), nil, true))
		}
		fmt.Fprintln(os.Stderr, "usage: evolvmem-agent <daemon|hook|agy-hook|mcp-proxy|setup-agent|status|self-test|sync-now|discover-history|pause|resume|enroll|install|uninstall|migrate-from-ps1|version>")
		os.Exit(2)
	}
	clientHome := config.ClientHome()
	switch os.Args[1] {
	case "version":
		fmt.Println(Version)
	case "hook":
		if len(os.Args) < 3 {
			os.Exit(2)
		}
		ev, _ := hooks.ParseEvent(os.Stdin)
		out := hooks.Run(os.Args[2], clientHome, ev)
		raw, _ := json.Marshal(out)
		fmt.Println(string(raw))
	case "agy-hook":
		if len(os.Args) < 3 {
			os.Exit(2)
		}
		ev, _ := hooks.ParseAntigravityEvent(os.Stdin)
		out := hooks.RunAntigravity(os.Args[2], clientHome, ev)
		raw, _ := json.Marshal(out)
		fmt.Println(string(raw))
	case "mcp-proxy":
		fs := flag.NewFlagSet("mcp-proxy", flag.ContinueOnError)
		agentFlag := fs.String("agent", "antigravity", "")
		_ = fs.Parse(os.Args[2:])
		if err := mcp.RunStdioProxy(clientHome, *agentFlag); err != nil {
			fmt.Fprintf(os.Stderr, "mcp-proxy error: %v\n", err)
			os.Exit(1)
		}
	case "pause":
		_ = os.MkdirAll(clientHome, 0o700)
		_ = os.WriteFile(collector.PauseFlagPath(clientHome), []byte(time.Now().UTC().Format(time.RFC3339)+"\n"), 0o600)
		fmt.Println(`{"ok":true,"paused":true}`)
	case "resume":
		_ = os.Remove(collector.PauseFlagPath(clientHome))
		fmt.Println(`{"ok":true,"paused":false}`)
	case "setup-agent":
		os.Exit(runSetupAgentCLI(clientHome, os.Args[2:]))
	case "status":
		printStatus(clientHome)
	case "self-test":
		if err := runSelfTest(clientHome); err != nil {
			fmt.Fprintf(os.Stderr, `{"ok":false,"error":%q}`+"\n", err.Error())
			os.Exit(1)
		}
		fmt.Printf(`{"ok":true,"version":%q,"client_kind":%q}`+"\n", Version, config.ClientKind)
	case "sync-now", "discover-history":
		os.Exit(runSyncOnce(clientHome))
	case "enroll":
		os.Exit(runEnrollCLI(clientHome, os.Args[2:], false))
	case "install":
		os.Exit(runInstallCLI(clientHome, os.Args[2:]))
	case "uninstall":
		os.Exit(runUninstallCLI(clientHome, os.Args[2:]))
	case "migrate-from-ps1":
		os.Exit(runMigrateFromPS1(clientHome, os.Args[2:]))
	case "daemon":
		os.Exit(runDaemon(clientHome))
	default:
		fmt.Fprintf(os.Stderr, "unknown command: %s\n", os.Args[1])
		os.Exit(2)
	}
}

func runSetupAgentCLI(clientHome string, argv []string) int {
	target := "all"
	if len(argv) > 0 && strings.TrimSpace(argv[0]) != "" {
		target = strings.ToLower(strings.TrimSpace(argv[0]))
	}
	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		cfg = &config.Config{}
		cfg.ApplyDefaults()
	}
	bootName := "evolvmem-bootstrap"
	if runtime.GOOS == "windows" {
		bootName = "evolvmem-bootstrap.exe"
	}
	bootExe := filepath.Join(clientHome, bootName)
	if target == "all" {
		results := hooks.SetupAllDetectedAgents(cfg, bootExe, Version)
		allOK := true
		for _, r := range results {
			if !r.OK {
				allOK = false
			}
		}
		raw, _ := json.MarshalIndent(map[string]any{"ok": allOK, "results": results}, "", "  ")
		fmt.Println(string(raw))
		if !allOK {
			return 1
		}
		return 0
	}
	res := hooks.SetupAgent(target, cfg, bootExe, Version)
	raw, _ := json.MarshalIndent(res, "", "  ")
	fmt.Println(string(raw))
	if !res.OK {
		return 1
	}
	return 0
}

func printStatus(clientHome string) {
	var st agentStatusSnapshot
	if err := config.ReadJSONFile(filepath.Join(clientHome, "agent-status.json"), &st); err != nil {
		st = agentStatusSnapshot{SchemaVersion: 1, ClientKind: config.ClientKind, Version: Version, Health: "starting"}
	}
	st.Paused = collector.IsPaused(clientHome)
	raw, _ := json.MarshalIndent(&st, "", "  ")
	fmt.Println(string(raw))
}

func runSelfTest(clientHome string) error {
	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		return fmt.Errorf("config_load_failed:%w", err)
	}
	pol := config.LoadServerPolicy(clientHome)
	tok, err := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
	if err != nil {
		return err
	}
	client := mcp.NewClient(cfg, pol, tok, 10*time.Second)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if _, err := client.CallTool(ctx, "memory_status", map[string]any{"detail": "revision"}, "", 0); err != nil {
		return fmt.Errorf("memory_status_failed:%w", err)
	}
	if _, err := sendHeartbeatNow(ctx, clientHome, cfg, pol, client, cfg.ReleaseChannel, "", collector.SyncSummary{}); err != nil {
		return fmt.Errorf("heartbeat_failed:%w", err)
	}
	return nil
}

func runSyncOnce(clientHome string) int {
	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		return 1
	}
	pol := config.LoadServerPolicy(clientHome)
	tok, err := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
	if err != nil {
		return 1
	}
	client := mcp.NewClient(cfg, pol, tok, time.Duration(cfg.UploadRPCTimeoutSeconds)*time.Second)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	sum := collector.SyncAll(ctx, clientHome, cfg, pol, client, true)
	_, _ = sendHeartbeatNow(ctx, clientHome, cfg, pol, client, cfg.ReleaseChannel, sum.LastSyncOKUTC, sum)
	raw, _ := json.Marshal(sum)
	fmt.Println(string(raw))
	return 0
}

func bootstrapExePath(clientHome string) string {
	name := "evolvmem-bootstrap"
	if runtime.GOOS == "windows" {
		name += ".exe"
	}
	return filepath.Join(clientHome, name)
}

func newRandomUUID4() (string, error) {
	var b [16]byte
	if _, err := io.ReadFull(rand.Reader, b[:]); err != nil {
		return "", err
	}
	b[6] = (b[6] & 0x0f) | 0x40
	b[8] = (b[8] & 0x3f) | 0x80
	return fmt.Sprintf("%08x-%04x-%04x-%04x-%012x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:16]), nil
}

func buildInstallConfig(existing *config.Config, url, expectedUser, deviceID, channel string) (*config.Config, error) {
	var cfg config.Config
	if existing != nil {
		cfg = *existing
	} else {
		cfg = config.Config{Version: 1}
	}
	if cfg.Version <= 0 {
		cfg.Version = 1
	}
	if u := strings.TrimSpace(url); u != "" {
		cfg.URL = u
	}
	if eu := strings.TrimSpace(expectedUser); eu != "" {
		cfg.ExpectedUser = eu
	}
	if did := strings.TrimSpace(deviceID); did != "" {
		cfg.DeviceID = did
	}
	if ch := strings.TrimSpace(channel); ch != "" {
		cfg.ReleaseChannel = ch
	}
	if strings.TrimSpace(cfg.URL) == "" {
		return nil, errors.New("missing_url")
	}
	if strings.TrimSpace(cfg.ExpectedUser) == "" {
		return nil, errors.New("missing_expected_user")
	}
	if strings.TrimSpace(cfg.DeviceID) == "" {
		id, err := newRandomUUID4()
		if err != nil {
			return nil, fmt.Errorf("device_id_gen_failed:%w", err)
		}
		cfg.DeviceID = "win-" + id
	}
	cfg.ApplyDefaults()
	return &cfg, nil
}

func copyFileVerified(src, dst string) error {
	raw, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	sum := sha256.Sum256(raw)
	if stale, gerr := filepath.Glob(dst + ".old.*"); gerr == nil {
		for _, p := range stale {
			_ = os.Remove(p)
		}
	}
	if existingRaw, rerr := os.ReadFile(dst); rerr == nil && sha256.Sum256(existingRaw) == sum {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	tmp := fmt.Sprintf("%s.tmp.%d", dst, os.Getpid())
	if err := os.WriteFile(tmp, raw, 0o755); err != nil {
		return err
	}
	gotRaw, rerr := os.ReadFile(tmp)
	if rerr != nil || sha256.Sum256(gotRaw) != sum {
		_ = os.Remove(tmp)
		return fmt.Errorf("copy_verify_failed:%s", filepath.Base(dst))
	}
	var old string
	if _, serr := os.Stat(dst); serr == nil {
		old = fmt.Sprintf("%s.old.%d", dst, time.Now().UnixNano())
		if rerr := os.Rename(dst, old); rerr != nil {
			old = ""
		}
	}
	if err := os.Rename(tmp, dst); err != nil {
		if old != "" {
			_ = os.Rename(old, dst)
		}
		_ = os.Remove(tmp)
		return err
	}
	if old != "" {
		_ = os.Remove(old)
	}
	return nil
}

func readFirstTokenLine(r io.Reader) (string, error) {
	sc := bufio.NewScanner(io.LimitReader(r, 16384))
	for sc.Scan() {
		line := strings.TrimSpace(strings.TrimLeft(sc.Text(), "\uFEFF \t\r\n"))
		if line != "" {
			return line, nil
		}
	}
	if err := sc.Err(); err != nil {
		return "", err
	}
	return "", errors.New("empty_token_stdin")
}

func isPathWithin(path, base string) bool {
	cp := strings.ToLower(filepath.Clean(path))
	cb := strings.ToLower(filepath.Clean(base))
	return cp == cb || strings.HasPrefix(cp, cb+string(filepath.Separator))
}

func runInstallCLI(clientHome string, argv []string) int {
	fs := flag.NewFlagSet("install", flag.ContinueOnError)
	urlFlag := fs.String("url", "", "")
	expectedUserFlag := fs.String("expected-user", "", "")
	tokenStdinFlag := fs.Bool("token-stdin", false, "")
	deviceIDFlag := fs.String("device-id", "", "")
	channelFlag := fs.String("channel", "", "")
	noStartFlag := fs.Bool("no-start", false, "")
	noAutostartFlag := fs.Bool("no-autostart", false, "")
	skipSelfTestFlag := fs.Bool("skip-self-test", false, "")
	if err := fs.Parse(argv); err != nil {
		return 2
	}

	if err := os.MkdirAll(clientHome, 0o755); err != nil {
		fmt.Fprintf(os.Stderr, "install mkdir failed: %v\n", err)
		return 1
	}
	existing, _ := config.LoadConfig(clientHome)
	cfg, err := buildInstallConfig(existing, *urlFlag, *expectedUserFlag, *deviceIDFlag, *channelFlag)
	if err != nil {
		fmt.Fprintf(os.Stderr, "install config failed: %v\n", err)
		return 1
	}

	if *tokenStdinFlag {
		rawTok, rerr := readFirstTokenLine(os.Stdin)
		if rerr != nil {
			fmt.Fprintf(os.Stderr, "install token read failed: %v\n", rerr)
			return 1
		}
		tok, verr := platform.ValidateToken(rawTok)
		if verr != nil {
			fmt.Fprintf(os.Stderr, "install token invalid: %v\n", verr)
			return 1
		}
		if serr := platform.SaveToken(clientHome, cfg.ExpectedUser, tok); serr != nil {
			fmt.Fprintf(os.Stderr, "install token save failed: %v\n", serr)
			return 1
		}
	} else {
		tok, lerr := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
		if lerr != nil {
			fmt.Fprintf(os.Stderr, "missing_token: %v\n", lerr)
			return 1
		}
		_ = platform.SaveToken(clientHome, cfg.ExpectedUser, tok)
	}

	if err := config.WriteJSONAtomic(config.ConfigPath(clientHome), cfg); err != nil {
		fmt.Fprintf(os.Stderr, "install write config failed: %v\n", err)
		return 1
	}

	verDir := updater.VersionDir(clientHome, Version)
	if exePath, eerr := os.Executable(); eerr == nil {
		srcDir := filepath.Dir(exePath)
		if !isPathWithin(srcDir, clientHome) {
			binNames := []string{updater.AgentBinaryName(), "evolvmem-bootstrap"}
			if runtime.GOOS == "windows" {
				binNames = []string{updater.AgentBinaryName(), "evolvmem-bootstrap.exe", updater.TrayBinaryName()}
			}
			for _, bname := range binNames {
				src := filepath.Join(srcDir, bname)
				if fi, serr := os.Stat(src); serr == nil && !fi.IsDir() {
					if cerr := copyFileVerified(src, filepath.Join(verDir, bname)); cerr != nil {
						fmt.Fprintf(os.Stderr, "install binary copy failed (%s): %v\n", bname, cerr)
						return 1
					}
				}
			}
			rootNames := []string{"evolvmem-bootstrap"}
			if runtime.GOOS == "windows" {
				rootNames = []string{updater.TrayBinaryName(), "evolvmem-bootstrap.exe"}
			}
			if _, serr := updater.SyncRootBinaries(clientHome, verDir, rootNames); serr != nil {
				fmt.Fprintf(os.Stderr, "install sync root binaries failed: %v\n", serr)
				return 1
			}
			var ptr updater.BootstrapPointer
			_ = config.ReadJSONFile(updater.PointerPath(clientHome), &ptr)
			ptr.SchemaVersion = 1
			if ptr.CurrentVersion != "" && ptr.CurrentVersion != Version {
				ptr.PreviousVersion = ptr.CurrentVersion
			}
			ptr.CurrentVersion = Version
			ptr.LastGoodVersion = Version
			ptr.PendingVersion = ""
			ptr.RollbackReason = ""
			ptr.UpdatedUTC = time.Now().UTC().Format(time.RFC3339Nano)
			if perr := config.WriteJSONAtomic(updater.PointerPath(clientHome), &ptr); perr != nil {
				fmt.Fprintf(os.Stderr, "install write pointer failed: %v\n", perr)
				return 1
			}
		}
	}

	bootExe := bootstrapExePath(clientHome)
	codexRoot := cfg.ResolveCodexRoot()
	codexPresent := false
	if fi, serr := os.Stat(codexRoot); serr == nil && fi.IsDir() {
		codexPresent = true
		if _, err := hooks.RepairCodexConfig(codexRoot, bootExe); err != nil {
			fmt.Fprintf(os.Stderr, "install codex hooks failed: %v\n", err)
			return 1
		}
	}
	agyConfigRoot := cfg.ResolveAntigravityConfigRoot()
	if _, err := hooks.EnsureAntigravityPlugin(agyConfigRoot, bootExe, Version, true); err != nil {
		fmt.Fprintf(os.Stderr, "install antigravity plugin failed: %v\n", err)
		return 1
	}
	if !*noAutostartFlag {
		if err := platform.InstallAutostart(clientHome, bootExe); err != nil {
			fmt.Fprintf(os.Stderr, "install autostart failed: %v\n", err)
			return 1
		}
		if runtime.GOOS == "windows" {
			trayExe := filepath.Join(clientHome, updater.TrayBinaryName())
			_ = platform.EnsureTrayShortcuts(trayExe)
		}
	}

	daemonState := "skipped"
	if !*noStartFlag {
		if unlock, lerr := platform.TryAcquireFileLock(filepath.Join(clientHome, "locks"), "bootstrap-daemon"); lerr == nil {
			unlock()
			if err := platform.SpawnBackgroundDaemon(bootExe, "run-daemon"); err == nil {
				daemonState = "started"
			}
		} else {
			_ = os.WriteFile(filepath.Join(clientHome, "restart.flag"), []byte(Version+"\n"), 0o600)
			daemonState = "restart_requested"
		}
		if runtime.GOOS == "windows" && os.Getenv("EVOLVMEM_NO_TRAY") == "" {
			trayExe := filepath.Join(clientHome, updater.TrayBinaryName())
			if _, serr := os.Stat(trayExe); serr == nil {
				_ = platform.SpawnBackgroundDaemon(trayExe)
			}
		}
	}

	selfTestState := "skipped"
	exitCode := 0
	if !*skipSelfTestFlag {
		if serr := runSelfTest(clientHome); serr != nil {
			selfTestState = serr.Error()
			exitCode = 1
		} else {
			selfTestState = "ok"
		}
	}
	out := map[string]any{
		"ok":                 exitCode == 0,
		"version":            Version,
		"client_home":        clientHome,
		"device_id":          cfg.DeviceID,
		"antigravity_plugin": filepath.Join(agyConfigRoot, "plugins", "evolvmem"),
		"codex_hooks":        codexPresent,
		"daemon":             daemonState,
		"self_test":          selfTestState,
	}
	raw, _ := json.Marshal(out)
	fmt.Println(string(raw))
	return exitCode
}

func runInstall(clientHome string) error {
	if code := runInstallCLI(clientHome, nil); code != 0 {
		return fmt.Errorf("install_exit_%d", code)
	}
	return nil
}

func runUninstallCLI(clientHome string, argv []string) int {
	fs := flag.NewFlagSet("uninstall", flag.ContinueOnError)
	purgeFlag := fs.Bool("purge", false, "")
	keepTokenFlag := fs.Bool("keep-token", false, "")
	noStopFlag := fs.Bool("no-stop", false, "")
	noAutostartFlag := fs.Bool("no-autostart", false, "")
	if err := fs.Parse(argv); err != nil {
		return 2
	}

	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		cfg = &config.Config{}
		cfg.ApplyDefaults()
	}

	var errs []string
	stoppedCount := 0
	if !*noStopFlag {
		stopped, serr := platform.StopClientProcesses(clientHome)
		stoppedCount = stopped
		if serr != nil {
			errs = append(errs, "stop_processes:"+serr.Error())
		}
		if stoppedCount > 0 && runtime.GOOS == "windows" {
			time.Sleep(350 * time.Millisecond)
		}
	}

	autostartRemoved := false
	if !*noAutostartFlag {
		if aerr := platform.UninstallAutostart(clientHome); aerr != nil {
			errs = append(errs, "uninstall_autostart:"+aerr.Error())
		} else {
			autostartRemoved = true
		}
		_ = platform.RemoveTrayShortcuts()
	}

	agyRemoved, agyErr := hooks.RemoveAntigravityPlugin(cfg.ResolveAntigravityConfigRoot())
	if agyErr != nil {
		errs = append(errs, "remove_antigravity_plugin:"+agyErr.Error())
	}

	codexRemoved, codexErr := hooks.RemoveCodexHooks(cfg.ResolveCodexRoot())
	if codexErr != nil {
		errs = append(errs, "remove_codex_hooks:"+codexErr.Error())
	}

	tokenDeleted := false
	if !*keepTokenFlag {
		if terr := platform.DeleteToken(clientHome, cfg.ExpectedUser); terr != nil {
			errs = append(errs, "delete_token:"+terr.Error())
		} else {
			tokenDeleted = true
		}
	}

	purged := false
	var remainingLocked []string
	if *purgeFlag {
		if entries, rerr := os.ReadDir(clientHome); rerr == nil {
			for _, ent := range entries {
				target := filepath.Join(clientHome, ent.Name())
				if remErr := os.RemoveAll(target); remErr != nil {
					remainingLocked = append(remainingLocked, ent.Name())
				}
			}
			if len(remainingLocked) == 0 {
				_ = os.Remove(clientHome)
			}
			purged = true
		} else if os.IsNotExist(rerr) {
			purged = true
		} else {
			errs = append(errs, "purge_client_home:"+rerr.Error())
		}
	}

	out := map[string]any{
		"ok":                        len(errs) == 0,
		"client_home":               clientHome,
		"stopped_processes":         stoppedCount,
		"autostart_removed":         autostartRemoved,
		"antigravity_plugin_removed": agyRemoved,
		"codex_hooks_removed":       codexRemoved,
		"token_deleted":             tokenDeleted,
		"purged":                    purged,
		"remaining_locked":          remainingLocked,
		"errors":                    errs,
	}
	raw, _ := json.Marshal(out)
	fmt.Println(string(raw))
	if len(errs) > 0 {
		return 1
	}
	return 0
}

func runMigrateFromPS1(clientHome string, argv []string) int {
	fs := flag.NewFlagSet("migrate-from-ps1", flag.ContinueOnError)
	homeFlag := fs.String("client-home", clientHome, "")
	verFlag := fs.String("version", Version, "")
	_ = fs.Parse(argv)
	home := *homeFlag
	targetVer := strings.TrimSpace(*verFlag)
	if targetVer == "" {
		targetVer = Version
	}

	cfg, err := config.LoadConfig(home)
	if err != nil {
		fmt.Fprintf(os.Stderr, "migrate config load failed: %v\n", err)
		return 1
	}
	tok, terr := platform.LoadToken(home, cfg.ExpectedUser, cfg.TokenEnvVar)
	if terr != nil {
		fmt.Fprintf(os.Stderr, "migrate token load failed: %v\n", terr)
		return 1
	}
	_ = platform.SaveToken(home, cfg.ExpectedUser, tok)

	bootExe := bootstrapExePath(home)
	if _, err := os.Stat(bootExe); err != nil {
		fmt.Fprintf(os.Stderr, "bootstrap missing: %v\n", err)
		return 1
	}
	ptr := updater.BootstrapPointer{
		SchemaVersion:   1,
		CurrentVersion:  targetVer,
		LastGoodVersion: targetVer,
		UpdatedUTC:      time.Now().UTC().Format(time.RFC3339Nano),
	}
	if err := config.WriteJSONAtomic(updater.PointerPath(home), &ptr); err != nil {
		return 1
	}
	if _, err := hooks.RepairCodexConfig(cfg.ResolveCodexRoot(), bootExe); err != nil {
		fmt.Fprintf(os.Stderr, "repair codex failed: %v\n", err)
		return 1
	}
	if err := platform.InstallAutostart(home, bootExe); err != nil {
		fmt.Fprintf(os.Stderr, "install autostart failed: %v\n", err)
		return 1
	}
	_ = platform.SpawnBackgroundDaemon(bootExe, "run-daemon")
	trayExe := filepath.Join(home, updater.TrayBinaryName())
	if _, err := os.Stat(trayExe); err == nil && os.Getenv("EVOLVMEM_NO_TRAY") == "" {
		_ = platform.SpawnBackgroundDaemon(trayExe)
	}
	fmt.Printf(`{"ok":true,"migrated_version":%q}`+"\n", targetVer)
	return 0
}

func compactErrorCodes(errs []string, maxEntries int) []string {
	if maxEntries <= 0 {
		maxEntries = 20
	}
	counts := make(map[string]int)
	for _, raw := range errs {
		msg := strings.TrimSpace(raw)
		if msg == "" {
			continue
		}
		runes := []rune(msg)
		if len(runes) > 120 {
			msg = string(runes[:120])
		}
		counts[msg]++
	}
	if len(counts) == 0 {
		return []string{}
	}
	type item struct {
		msg   string
		count int
	}
	items := make([]item, 0, len(counts))
	for m, c := range counts {
		items = append(items, item{msg: m, count: c})
	}
	sort.Slice(items, func(i, j int) bool {
		if items[i].count != items[j].count {
			return items[i].count > items[j].count
		}
		return items[i].msg < items[j].msg
	})
	limit := maxEntries
	truncated := len(items) > maxEntries
	if truncated {
		limit = maxEntries
	}
	out := make([]string, 0, limit+1)
	for i := 0; i < len(items) && i < limit; i++ {
		if items[i].count > 1 {
			out = append(out, fmt.Sprintf("%s (x%d)", items[i].msg, items[i].count))
		} else {
			out = append(out, items[i].msg)
		}
	}
	if truncated {
		out = append(out, fmt.Sprintf("... (+%d more)", len(items)-limit))
	}
	return out
}

func sendHeartbeatNow(ctx context.Context, clientHome string, cfg *config.Config, pol *config.ServerPolicy, client *mcp.Client, activeChannel, lastSyncOKUTC string, sum collector.SyncSummary) (*mcp.HeartbeatReply, error) {
	freeBytes, _ := platform.DiskFreeBytes(clientHome)
	hkStatus := hooks.ClientHooksHealth(cfg.ResolveCodexRoot(), cfg.ResolveAntigravityConfigRoot(), bootstrapExePath(clientHome))
	workerStatus := "idle"
	if collector.IsPaused(clientHome) {
		workerStatus = "paused"
	} else if sum.PendingFailed > 0 || len(sum.Errors) > 0 {
		workerStatus = "retry_pending"
	}
	ch := strings.TrimSpace(activeChannel)
	if ch == "" {
		ch = cfg.ReleaseChannel
	}
	hb := &mcp.HeartbeatPayload{
		DeviceID:              cfg.DeviceID,
		ClientKind:            config.ClientKind,
		Version:               Version,
		Channel:               ch,
		LastSyncOKUTC:         lastSyncOKUTC,
		PendingVersions:       sum.Pending,
		PendingFailedVersions: sum.PendingFailed,
		ErrorCodes:            compactErrorCodes(sum.Errors, 20),
		HooksStatus:           hkStatus,
		DiskFreeBytes:         freeBytes,
		WorkerStatus:          workerStatus,
	}
	reply, err := client.SendHeartbeat(ctx, hb)
	if err != nil {
		return nil, err
	}
	if reply.Policy != nil {
		_ = config.SaveServerPolicy(clientHome, reply.Policy)
	}
	return reply, nil
}

func runDaemon(clientHome string) int {
	unlock, err := platform.TryAcquireFileLock(filepath.Join(clientHome, "locks"), "agent-daemon")
	if err != nil {
		return 0
	}
	defer unlock()

	cfg, err := config.LoadConfig(clientHome)
	if err != nil {
		return 1
	}
	pol := config.LoadServerPolicy(clientHome)
	tok, err := platform.LoadToken(clientHome, cfg.ExpectedUser, cfg.TokenEnvVar)
	if err != nil {
		return 1
	}
	bootExe := bootstrapExePath(clientHome)
	if runtime.GOOS == "windows" {
		if exePath, eerr := os.Executable(); eerr == nil {
			_, _ = updater.SyncRootBinaries(clientHome, filepath.Dir(exePath), []string{updater.TrayBinaryName(), "evolvmem-bootstrap.exe"})
		}
		if os.Getenv("EVOLVMEM_NO_AUTOSTART_REPAIR") == "" {
			go func() { _ = platform.EnsureAutostartSilent(clientHome, bootExe) }()
		}
	}
	_, _ = hooks.RepairCodexConfig(cfg.ResolveCodexRoot(), bootExe)
	_, _ = hooks.EnsureAntigravityPlugin(cfg.ResolveAntigravityConfigRoot(), bootExe, Version, false)

	client := mcp.NewClient(cfg, pol, tok, time.Duration(cfg.UploadRPCTimeoutSeconds)*time.Second)

	// Launch tray on Windows if present and not suppressed
	if runtime.GOOS == "windows" && os.Getenv("EVOLVMEM_NO_TRAY") == "" {
		trayExe := filepath.Join(clientHome, updater.TrayBinaryName())
		if _, serr := os.Stat(trayExe); serr == nil {
			_ = platform.SpawnBackgroundDaemon(trayExe)
		}
	}

	var lastSum collector.SyncSummary
	activeChannel := cfg.ReleaseChannel
	lastSyncOKUTC := ""
	lastHeartbeatOKUTC := ""
	var lastPrune time.Time
	maybePrune := func() {
		if !lastPrune.IsZero() && time.Since(lastPrune) < 24*time.Hour {
			return
		}
		var ptr updater.BootstrapPointer
		_ = config.ReadJSONFile(updater.PointerPath(clientHome), &ptr)
		_, _ = updater.PruneVersions(clientHome, []string{
			Version, ptr.CurrentVersion, ptr.PreviousVersion, ptr.LastGoodVersion, ptr.PendingVersion,
		}, 2)
		lastPrune = time.Now()
	}

	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	reply, hErr := sendHeartbeatNow(ctx, clientHome, cfg, pol, client, activeChannel, lastSyncOKUTC, lastSum)
	cancel()
	if hErr == nil && reply != nil {
		if strings.TrimSpace(reply.Channel) != "" {
			activeChannel = strings.TrimSpace(reply.Channel)
		}
		lastHeartbeatOKUTC = time.Now().UTC().Format(time.RFC3339Nano)
		if reply.Policy != nil {
			pol = reply.Policy
		}
		_ = config.WriteJSONAtomic(updater.HealthOKPath(clientHome, Version), map[string]any{
			"version": Version,
			"ok_utc":  lastHeartbeatOKUTC,
		})
		maybePrune()
	}
	writeAgentStatus(clientHome, cfg, activeChannel, lastHeartbeatOKUTC, lastSum, hErr)

	syncTick := time.NewTicker(60 * time.Second)
	hbDur := time.Duration(cfg.HeartbeatIntervalSeconds) * time.Second
	if hbDur < 60*time.Second {
		hbDur = 300 * time.Second
	}
	hbTick := time.NewTicker(hbDur)
	updDur := time.Duration(cfg.AutoUpdateIntervalSeconds) * time.Second
	if updDur < 60*time.Second {
		updDur = 600 * time.Second
	}
	updTick := time.NewTicker(updDur)
	defer syncTick.Stop()
	defer hbTick.Stop()
	defer updTick.Stop()

	for {
		select {
		case <-syncTick.C:
			restartFlag := filepath.Join(clientHome, "restart.flag")
			if _, serr := os.Stat(restartFlag); serr == nil {
				_ = os.Remove(restartFlag)
				return updater.UpdateExitCode
			}
			if newCfg, cerr := config.LoadConfig(clientHome); cerr == nil {
				cfg = newCfg
			}
			pol = config.LoadServerPolicy(clientHome)
			_, _ = hooks.RepairCodexConfig(cfg.ResolveCodexRoot(), bootExe)
			_, _ = hooks.EnsureAntigravityPlugin(cfg.ResolveAntigravityConfigRoot(), bootExe, Version, false)
			client = mcp.NewClient(cfg, pol, tok, time.Duration(cfg.UploadRPCTimeoutSeconds)*time.Second)
			sctx, scancel := context.WithTimeout(context.Background(), 4*time.Minute)
			sum := collector.SyncAll(sctx, clientHome, cfg, pol, client, true)
			scancel()
			if sum.LastSyncOKUTC != "" {
				lastSyncOKUTC = sum.LastSyncOKUTC
			} else {
				sum.LastSyncOKUTC = lastSyncOKUTC
			}
			lastSum = sum
			writeAgentStatus(clientHome, cfg, activeChannel, lastHeartbeatOKUTC, lastSum, nil)

		case <-hbTick.C:
			hctx, hcancel := context.WithTimeout(context.Background(), 15*time.Second)
			r, herr := sendHeartbeatNow(hctx, clientHome, cfg, pol, client, activeChannel, lastSyncOKUTC, lastSum)
			hcancel()
			if herr == nil && r != nil {
				if strings.TrimSpace(r.Channel) != "" {
					activeChannel = strings.TrimSpace(r.Channel)
				}
				lastHeartbeatOKUTC = time.Now().UTC().Format(time.RFC3339Nano)
				if r.Policy != nil {
					pol = r.Policy
				}
				_ = config.WriteJSONAtomic(updater.HealthOKPath(clientHome, Version), map[string]any{
					"version": Version,
					"ok_utc":  lastHeartbeatOKUTC,
				})
				maybePrune()
			}
			writeAgentStatus(clientHome, cfg, activeChannel, lastHeartbeatOKUTC, lastSum, herr)

		case <-updTick.C:
			if !cfg.AutoUpdateEnabled() {
				continue
			}
			uctx, ucancel := context.WithTimeout(context.Background(), 2*time.Minute)
			_, staged, _, _ := updater.CheckAndStage(uctx, clientHome, Version, client)
			ucancel()
			if staged {
				return updater.UpdateExitCode
			}
		}
	}
}

func writeAgentStatus(clientHome string, cfg *config.Config, activeChannel, lastHeartbeatOKUTC string, sum collector.SyncSummary, hbErr error) {
	health := "healthy"
	errs := compactErrorCodes(sum.Errors, 20)
	if collector.IsPaused(clientHome) {
		health = "paused"
	} else if hbErr != nil {
		health = "error"
		errs = compactErrorCodes(append(errs, hbErr.Error()), 20)
	} else if sum.PendingFailed > 0 || len(errs) > 0 {
		health = "warning"
	}
	ch := strings.TrimSpace(activeChannel)
	if ch == "" {
		ch = cfg.ReleaseChannel
	}
	st := agentStatusSnapshot{
		SchemaVersion: 1,
		ClientKind:    config.ClientKind,
		Version:       Version,
		Channel:       ch,
		Health:        health,
		Paused:        collector.IsPaused(clientHome),
		HooksStatus:   hooks.ClientHooksHealth(cfg.ResolveCodexRoot(), cfg.ResolveAntigravityConfigRoot(), bootstrapExePath(clientHome)),
		LastSyncOKUTC: sum.LastSyncOKUTC,
		LastHeartbeat: lastHeartbeatOKUTC,
		Discovered:    sum.Discovered,
		PendingFailed: sum.PendingFailed,
		Errors:        errs,
		WebURL:        config.ResolveWebConsoleURL(cfg.URL),
		UpdatedUTC:    time.Now().UTC().Format(time.RFC3339Nano),
	}
	_ = config.WriteJSONAtomic(filepath.Join(clientHome, "agent-status.json"), &st)
}
