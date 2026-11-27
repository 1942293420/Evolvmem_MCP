package hooks

import (
	"crypto/sha256"
	"encoding/hex"
	"regexp"
	"strings"
)

var (
	ansiRe       = regexp.MustCompile(`\x1b\[[0-?]*[ -/]*[@-~]`)
	timeRe       = regexp.MustCompile(`\b\d{4}-\d\d-\d\d(?:[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)?|\b\d\d:\d\d:\d\d(?:[.,]\d+)?\b`)
	quotedPathRe = regexp.MustCompile(`(["'])(?:[A-Za-z]:[\\/]|/|\\\\|\.\.?[\\/]).*?["']`)
	winPathRe    = regexp.MustCompile(`(?:[A-Za-z]:[\\/]|\\\\)[^'"\r\n,;|]+`)
	posixPathRe  = regexp.MustCompile(`(?:/|\.\.?/|~/)[^\s,;'"()]+|(?:[\w.-]+/)+[\w.-]+(?::\d+){0,2}`)
	lineRe       = regexp.MustCompile(`(?i)\b(?:line|column|col)\s*[:#]?\s*\d+\b|\b[\w.-]+\.(?:py|js|ts|rs|go|java|cs):\d+(?::\d+)?`)
	psIDRe       = regexp.MustCompile(`(?i)\bFullyQualifiedErrorId\s*:\s*([A-Za-z_][\w.]{2,96}),Microsoft\.PowerShell\.Commands\.([A-Za-z]+)Command\b`)
	psPathRe     = regexp.MustCompile(`(?i)\b(Get-Content|Get-Item|Set-Location)\s*:\s*[^\n]{0,200}?(?:Cannot find path|找不到路径)`)
	moduleRe     = regexp.MustCompile(`(?i)\b(?:ModuleNotFoundError\s*:\s*No module named|Cannot find module|Cannot find package|ImportError\s*:\s*cannot import name|No module named)\s+['"]?([A-Za-z0-9_.@/-]{1,120})`)
	codeRe       = regexp.MustCompile(`\b(?:ENOENT|EACCES|EPERM|EPIPE|ETIMEDOUT|ECONNREFUSED|ECONNRESET|SQLSTATE\s*[A-Z0-9]{5}|exit code\s*-?\d+)\b`)
	opRe         = regexp.MustCompile(`(?i)\b(open|spawn|connect|unlink|mkdir|rmdir|lstat|stat|rename|listen|read|write)\b`)
	excRe        = regexp.MustCompile(`\b([A-Za-z][\w.]{1,100}(?:Error|Exception))\s*:\s*([^\r\n]{1,400})`)
	wordRe       = regexp.MustCompile(`[a-z][a-z0-9_-]{1,60}|[\p{Han}]{2,}`)
)

var genericCodes = map[string]bool{
	"ENOENT": true, "EACCES": true, "EPIPE": true, "ETIMEDOUT": true, "ECONNREFUSED": true, "ECONNRESET": true,
}

var emptyWords = map[string]bool{
	"error": true, "exception": true, "failed": true, "failure": true, "unknown": true, "request": true,
	"timeout": true, "invalid": true, "at": true, "in": true, "on": true, "for": true, "with": true,
	"is": true, "the": true, "a": true, "an": true,
}

var knownMechanisms = []string{
	"permission denied", "no such file or directory", "address already in use",
	"connection refused", "certificate verify failed", "ssl handshake",
	"disk full", "no space left on device", "read-only file system",
}

func shaHex(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

// EventKey generates the deduplicated key sent in pitfall instant-trigger recall calls.
func EventKey(client, callID string) string {
	return shaHex(client + "\x00" + callID)
}

// ErrorSignature computes a privacy-preserving normalized error fingerprint (family + SHA-256 digest only).
func ErrorSignature(text string) string {
	if text == "" {
		return ""
	}
	if len(text) > 16384 {
		text = text[len(text)-16384:]
	}
	text = ansiRe.ReplaceAllString(text, "")
	text = timeRe.ReplaceAllString(text, " ")

	if m := psIDRe.FindStringSubmatch(text); len(m) == 3 {
		return "p1-mechanism-" + shaHex("powershell:"+strings.ToLower(m[2])+":"+strings.ToLower(m[1]))
	}
	if m := psPathRe.FindStringSubmatch(text); len(m) == 2 {
		name := strings.ReplaceAll(strings.ToLower(m[1]), "-", "")
		return "p1-mechanism-" + shaHex("powershell:"+name+":pathnotfound")
	}
	if m := moduleRe.FindStringSubmatch(text); len(m) == 2 {
		return "p1-module-" + shaHex("module "+m[1])
	}

	norm := quotedPathRe.ReplaceAllString(text, " ")
	norm = winPathRe.ReplaceAllString(norm, " ")
	norm = posixPathRe.ReplaceAllString(norm, " ")
	norm = lineRe.ReplaceAllString(norm, " ")

	if loc := codeRe.FindStringIndex(norm); loc != nil {
		mech := strings.ToUpper(regexp.MustCompile(`[^A-Za-z0-9_]`).ReplaceAllString(norm[loc[0]:loc[1]], ""))
		if genericCodes[mech] {
			start := loc[0] - 45
			if start < 0 {
				start = 0
			}
			end := loc[1] + 140
			if end > len(norm) {
				end = len(norm)
			}
			op := opRe.FindString(norm[start:end])
			if op == "" {
				return ""
			}
			mech += ":" + strings.ToLower(op)
		}
		return "p1-code-" + shaHex(mech)
	}

	lowNorm := strings.ToLower(norm)
	for _, phr := range knownMechanisms {
		if strings.Contains(lowNorm, phr) {
			return "p1-mechanism-" + shaHex(phr)
		}
	}

	excs := excRe.FindAllStringSubmatch(norm, -1)
	if len(excs) == 0 {
		return ""
	}
	last := excs[len(excs)-1]
	words := wordRe.FindAllString(strings.ToLower(last[2]), -1)
	distinct := map[string]bool{}
	for _, w := range words {
		if !emptyWords[w] {
			distinct[w] = true
		}
	}
	if len(distinct) < 2 {
		return ""
	}
	return "p1-diagnostic-" + shaHex(strings.ToLower(last[1])+":"+strings.Join(words, " "))
}
