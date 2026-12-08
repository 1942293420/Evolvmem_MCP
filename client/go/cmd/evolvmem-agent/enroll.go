package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"evolvmem/agent/internal/config"
	"evolvmem/agent/internal/mcp"
	"evolvmem/agent/internal/platform"
	"evolvmem/agent/internal/updater"
)

// DefaultEnrollServer can be overridden at build time via -ldflags "-X main.DefaultEnrollServer=...".
var DefaultEnrollServer = "http://192.168.1.135:9378"

var enrollInstallFn = defaultEnrollInstall
var enrollWaitAuthFn = defaultEnrollWaitAuth

type enrollStartResponse struct {
	DeviceCode      string `json:"device_code"`
	UserCode        string `json:"user_code"`
	VerificationURI string `json:"verification_uri"`
	ExpiresIn       int    `json:"expires_in"`
	Interval        int    `json:"interval"`
	Error           string `json:"error"`
}

type enrollPollResponse struct {
	Status       string `json:"status"`
	Token        string `json:"token"`
	ExpectedUser string `json:"expected_user"`
	MCPURL       string `json:"mcp_url"`
	UserID       string `json:"user_id"`
	DeviceID     string `json:"device_id"`
	Error        string `json:"error"`
}

func openBrowserURL(url string) {
	u := strings.TrimSpace(url)
	if u == "" {
		return
	}
	var cmd *exec.Cmd
	switch runtime.GOOS {
	case "windows":
		cmd = exec.Command("rundll32", "url.dll,FileProtocolHandler", u)
		platform.HideChildWindow(cmd)
	case "darwin":
		cmd = exec.Command("open", u)
	default:
		cmd = exec.Command("xdg-open", u)
	}
	_ = cmd.Start()
}

func defaultDeviceIDPrefix() string {
	if runtime.GOOS == "windows" {
		return "win-"
	}
	return runtime.GOOS + "-"
}

func normalizeEnrollServerBase(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		s = DefaultEnrollServer
	}
	s = strings.TrimRight(s, "/")
	if strings.HasSuffix(strings.ToLower(s), "/mcp") {
		s = s[:len(s)-4]
	}
	return strings.TrimRight(s, "/")
}

func defaultEnrollWaitAuth(ctx context.Context, cfg *config.Config, pol *config.ServerPolicy, token string) error {
	mc := mcp.NewClient(cfg, pol, token, 15*time.Second)
	var lastErr error
	for i := 0; i < 15; i++ {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		reqCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
		_, err := mc.FetchManifest(reqCtx)
		cancel()
		if err == nil {
			return nil
		}
		lastErr = err
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(2 * time.Second):
		}
	}
	return fmt.Errorf("enroll_auth_timeout:%v", lastErr)
}

func hasSiblingInstallBinaries(exeDir string) bool {
	boot := "evolvmem-bootstrap"
	if runtime.GOOS == "windows" {
		boot = "evolvmem-bootstrap.exe"
	}
	if fi, err := os.Stat(filepath.Join(exeDir, boot)); err != nil || fi.IsDir() {
		return false
	}
	if runtime.GOOS == "windows" {
		if fi, err := os.Stat(filepath.Join(exeDir, updater.TrayBinaryName())); err != nil || fi.IsDir() {
			return false
		}
	}
	return true
}

func defaultEnrollInstall(clientHome string, installArgs []string, mc *mcp.Client) int {
	if exePath, err := os.Executable(); err == nil {
		exeDir := filepath.Dir(exePath)
		if !isPathWithin(exeDir, clientHome) && hasSiblingInstallBinaries(exeDir) {
			return runInstallCLI(clientHome, installArgs)
		}
	}

	tmpDir, err := os.MkdirTemp("", "evolvmem-setup-*")
	if err != nil {
		fmt.Fprintf(os.Stderr, "创建临时解压目录失败: %v\n", err)
		return 1
	}
	defer os.RemoveAll(tmpDir)

	fmt.Println("正在下载并校验最新签名客户端组件...")
	dlCtx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	ver, derr := updater.DownloadRelease(dlCtx, mc, tmpDir)
	cancel()
	if derr != nil {
		fmt.Fprintf(os.Stderr, "下载客户端失败: %v\n", derr)
		return 1
	}
	fmt.Printf("已校验客户端版本：%s，正在写入配置与 Antigravity 插件...\n", ver)

	agentExe := filepath.Join(tmpDir, updater.AgentBinaryName())
	args := append([]string{"install"}, installArgs...)
	cmd := exec.Command(agentExe, args...)
	cmd.Stdin = os.Stdin
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	if rerr := cmd.Run(); rerr != nil {
		if ee, ok := rerr.(*exec.ExitError); ok {
			return ee.ExitCode()
		}
		fmt.Fprintf(os.Stderr, "执行安装失败: %v\n", rerr)
		return 1
	}
	return 0
}

func postEnrollJSON(httpClient *http.Client, endpoint string, bodyObj any, out any) (int, error) {
	raw, err := json.Marshal(bodyObj)
	if err != nil {
		return 0, err
	}
	req, err := http.NewRequest(http.MethodPost, endpoint, bytes.NewReader(raw))
	if err != nil {
		return 0, err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := httpClient.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	respBytes, rerr := io.ReadAll(io.LimitReader(resp.Body, 1024*1024))
	if rerr != nil {
		return resp.StatusCode, rerr
	}
	if len(bytes.TrimSpace(respBytes)) > 0 && out != nil {
		_ = json.Unmarshal(respBytes, out)
	}
	return resp.StatusCode, nil
}

func waitInteractiveEnter(interactive, noPause bool) {
	if !interactive || noPause {
		return
	}
	fmt.Print("\n按回车键关闭...")
	_, _ = bufio.NewReader(os.Stdin).ReadString('\n')
}

func runEnrollCLI(clientHome string, argv []string, interactive bool) int {
	platform.EnableUTF8Console()

	fs := flag.NewFlagSet("enroll", flag.ContinueOnError)
	serverFlag := fs.String("server", DefaultEnrollServer, "")
	hostLabel, _ := os.Hostname()
	deviceLabelFlag := fs.String("device-label", hostLabel, "")
	channelFlag := fs.String("channel", "", "")
	noBrowserFlag := fs.Bool("no-browser", false, "")
	noPauseFlag := fs.Bool("no-pause", false, "")
	noStartFlag := fs.Bool("no-start", false, "")
	noAutostartFlag := fs.Bool("no-autostart", false, "")
	skipSelfTestFlag := fs.Bool("skip-self-test", false, "")
	if err := fs.Parse(argv); err != nil {
		return 2
	}

	defer func() {
		waitInteractiveEnter(interactive, *noPauseFlag)
	}()

	var installArgs []string
	if ch := strings.TrimSpace(*channelFlag); ch != "" {
		installArgs = append(installArgs, "--channel", ch)
	}
	if *noStartFlag {
		installArgs = append(installArgs, "--no-start")
	}
	if *noAutostartFlag {
		installArgs = append(installArgs, "--no-autostart")
	}
	if *skipSelfTestFlag {
		installArgs = append(installArgs, "--skip-self-test")
	}

	existing, _ := config.LoadConfig(clientHome)
	deviceID := ""
	if existing != nil {
		deviceID = strings.TrimSpace(existing.DeviceID)
	}
	if deviceID == "" {
		uidPart, err := newRandomUUID4()
		if err != nil {
			fmt.Fprintf(os.Stderr, "生成设备标识失败: %v\n", err)
			return 1
		}
		deviceID = defaultDeviceIDPrefix() + uidPart
	}

	serverBase := normalizeEnrollServerBase(*serverFlag)
	httpClient := &http.Client{
		Transport: &http.Transport{Proxy: nil},
		Timeout:   15 * time.Second,
	}

	var startResp enrollStartResponse
	st, err := postEnrollJSON(httpClient, serverBase+"/agent/enroll/start", map[string]string{
		"device_id":      deviceID,
		"device_label":   strings.TrimSpace(*deviceLabelFlag),
		"platform":       runtime.GOOS + "-" + runtime.GOARCH,
		"client_version": Version,
	}, &startResp)
	if err != nil {
		fmt.Fprintf(os.Stderr, "连接 EvolvMem 服务器失败（%s）: %v\n", serverBase, err)
		return 1
	}
	if st != http.StatusOK || startResp.DeviceCode == "" || startResp.UserCode == "" {
		fmt.Fprintf(os.Stderr, "申请设备接入码失败（HTTP %d）: %s\n", st, startResp.Error)
		return 1
	}

	fmt.Println("====================================================")
	fmt.Println("  EvolvMem 一键接入授权")
	fmt.Println("  请在浏览器打开以下地址并确认校验码：")
	fmt.Printf("  授权地址：%s\n", startResp.VerificationURI)
	fmt.Printf("  校验码  ：%s\n", startResp.UserCode)
	fmt.Println("====================================================")
	if !*noBrowserFlag {
		openBrowserURL(startResp.VerificationURI)
	}

	pollInterval := startResp.Interval
	if pollInterval < 2 {
		pollInterval = 2
	}
	expiresIn := startResp.ExpiresIn
	if expiresIn <= 0 {
		expiresIn = 600
	}
	deadline := time.Now().Add(time.Duration(expiresIn+10) * time.Second)

	var approved *enrollPollResponse
	for time.Now().Before(deadline) {
		time.Sleep(time.Duration(pollInterval) * time.Second)
		var pollResp enrollPollResponse
		pst, perr := postEnrollJSON(httpClient, serverBase+"/agent/enroll/poll", map[string]string{
			"device_code": startResp.DeviceCode,
		}, &pollResp)
		if perr != nil {
			continue
		}
		if pst != http.StatusOK && pollResp.Status == "" {
			fmt.Fprintf(os.Stderr, "轮询授权状态失败（HTTP %d）: %s\n", pst, pollResp.Error)
			return 1
		}
		switch pollResp.Status {
		case "authorization_pending":
			continue
		case "slow_down":
			pollInterval += 2
			continue
		case "access_denied":
			fmt.Fprintln(os.Stderr, "授权已被拒绝。")
			return 1
		case "expired_token":
			fmt.Fprintln(os.Stderr, "授权码已过期，请重新运行安装包。")
			return 1
		case "invalid_device_code":
			fmt.Fprintln(os.Stderr, "设备码无效或已被使用，请重新运行安装包。")
			return 1
		case "approved":
			if strings.TrimSpace(pollResp.Token) == "" || strings.TrimSpace(pollResp.ExpectedUser) == "" {
				fmt.Fprintln(os.Stderr, "服务器返回的授权凭据不完整。")
				return 1
			}
			approved = &pollResp
		}
		if approved != nil {
			break
		}
	}
	if approved == nil {
		fmt.Fprintln(os.Stderr, "等待浏览器授权超时，请重新运行。")
		return 1
	}

	fmt.Println("浏览器已授权，正在保存配置与设备凭据...")
	mcpURL := strings.TrimSpace(approved.MCPURL)
	if mcpURL == "" {
		mcpURL = serverBase + "/mcp"
	}
	cfg, cerr := buildInstallConfig(existing, mcpURL, approved.ExpectedUser, deviceID, *channelFlag)
	if cerr != nil {
		fmt.Fprintf(os.Stderr, "生成客户端配置失败: %v\n", cerr)
		return 1
	}
	if werr := config.WriteJSONAtomic(config.ConfigPath(clientHome), cfg); werr != nil {
		fmt.Fprintf(os.Stderr, "写入配置文件失败: %v\n", werr)
		return 1
	}
	if serr := platform.SaveToken(clientHome, cfg.ExpectedUser, approved.Token); serr != nil {
		fmt.Fprintf(os.Stderr, "保存设备凭据失败: %v\n", serr)
		return 1
	}

	pol := config.LoadServerPolicy(clientHome)
	authCtx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	aerr := enrollWaitAuthFn(authCtx, cfg, pol, approved.Token)
	cancel()
	if aerr != nil {
		fmt.Fprintf(os.Stderr, "等待服务器同步新凭据超时: %v\n", aerr)
		return 1
	}

	mc := mcp.NewClient(cfg, pol, approved.Token, 60*time.Second)
	code := enrollInstallFn(clientHome, installArgs, mc)
	if code != 0 {
		fmt.Fprintf(os.Stderr, "安装未能完成（退出码 %d）。\n", code)
		return code
	}

	fmt.Println("✅ 已接入。请完全退出并重新打开 Antigravity。")
	return 0
}
