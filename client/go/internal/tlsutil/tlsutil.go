package tlsutil

import (
	"crypto/tls"
	"crypto/x509"
	_ "embed"
	"net/http"
	"os"
	"strings"
	"time"
)

//go:embed lan_ca.pem
var embeddedLanCA []byte

// RootCAs returns a CertPool containing the system roots (when available) plus the embedded EvolvMem LAN CA.
func RootCAs() *x509.CertPool {
	pool, err := x509.SystemCertPool()
	if err != nil || pool == nil {
		pool = x509.NewCertPool()
	}
	if len(embeddedLanCA) > 0 {
		pool.AppendCertsFromPEM(embeddedLanCA)
	}
	if extra := strings.TrimSpace(os.Getenv("EVOLVMEM_LAN_CA_FILE")); extra != "" {
		if raw, err := os.ReadFile(extra); err == nil {
			pool.AppendCertsFromPEM(raw)
		}
	}
	return pool
}

// NewHTTPClient returns an http.Client trusting the embedded EvolvMem internal LAN Root CA with TLS 1.2+.
func NewHTTPClient(timeout time.Duration) *http.Client {
	if timeout <= 0 {
		timeout = 30 * time.Second
	}
	tr := &http.Transport{
		TLSClientConfig: &tls.Config{
			RootCAs:    RootCAs(),
			MinVersion: tls.VersionTLS12,
		},
		MaxIdleConns:        8,
		IdleConnTimeout:     60 * time.Second,
		TLSHandshakeTimeout: 5 * time.Second,
	}
	return &http.Client{
		Timeout:   timeout,
		Transport: tr,
	}
}
