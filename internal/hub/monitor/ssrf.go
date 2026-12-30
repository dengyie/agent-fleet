package monitor

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	defaultProbeTimeout = 10 * time.Second
	maxRedirects        = 10
)

// ErrSSRFBlocked indicates a probe or webhook URL resolved to a disallowed scheme or network address.
var ErrSSRFBlocked = errors.New("probe target blocked by SSRF policy")

// ValidateProbeURL validates that rawURL is an http/https URL and, unless allowPrivate is true,
// ensures its literal IP or resolved DNS addresses are publicly routable.
func ValidateProbeURL(rawURL string, allowPrivate bool) (*url.URL, error) {
	u, err := parseHTTPProbeURL(rawURL)
	if err != nil {
		return nil, err
	}
	if err := validateProbeHost(u.Hostname(), allowPrivate); err != nil {
		return nil, err
	}
	return u, nil
}

// ValidateConfiguredURL validates a user-configured http/https URL at save time
// without performing external DNS lookups, so offline/CI/proxied environments
// never reject unresolvable public hostnames while literal private IPs and
// local/internal hostnames are still blocked immediately unless allowPrivate is true.
func ValidateConfiguredURL(rawURL string, allowPrivate bool) (*url.URL, error) {
	u, err := parseHTTPProbeURL(rawURL)
	if err != nil {
		return nil, err
	}
	if allowPrivate {
		return u, nil
	}
	host := u.Hostname()
	if addr, parseErr := netip.ParseAddr(host); parseErr == nil {
		if err := validateAddr(addr); err != nil {
			return nil, err
		}
		return u, nil
	}
	h := strings.TrimSuffix(strings.ToLower(strings.TrimSpace(host)), ".")
	if h == "localhost" ||
		h == "ip6-localhost" ||
		h == "ip6-loopback" ||
		strings.HasSuffix(h, ".localhost") ||
		strings.HasSuffix(h, ".local") ||
		strings.HasSuffix(h, ".internal") {
		return nil, fmt.Errorf("%w: disallowed local host %q", ErrSSRFBlocked, host)
	}
	return u, nil
}

func parseHTTPProbeURL(rawURL string) (*url.URL, error) {
	trimmed := strings.TrimSpace(rawURL)
	if trimmed == "" {
		return nil, fmt.Errorf("%w: url must not be empty", ErrSSRFBlocked)
	}

	u, err := url.Parse(trimmed)
	if err != nil {
		return nil, fmt.Errorf("%w: parse url: %v", ErrSSRFBlocked, err)
	}

	scheme := strings.ToLower(u.Scheme)
	if scheme != "http" && scheme != "https" {
		return nil, fmt.Errorf("%w: unsupported scheme %q", ErrSSRFBlocked, u.Scheme)
	}

	if u.Hostname() == "" {
		return nil, fmt.Errorf("%w: missing host", ErrSSRFBlocked)
	}

	if portStr := u.Port(); portStr != "" {
		port, convErr := strconv.Atoi(portStr)
		if convErr != nil || port < 1 || port > 65535 {
			return nil, fmt.Errorf("%w: invalid port %q", ErrSSRFBlocked, portStr)
		}
	}
	return u, nil
}

// ValidateProbeHostPort validates a host or host:port target (such as a TCP target) against SSRF rules.
func ValidateProbeHostPort(target string, allowPrivate bool) (string, error) {
	trimmed := strings.TrimSpace(target)
	if trimmed == "" {
		return "", fmt.Errorf("%w: target must not be empty", ErrSSRFBlocked)
	}
	host, portStr, err := net.SplitHostPort(trimmed)
	if err != nil {
		return "", fmt.Errorf("%w: invalid host:port %q", ErrSSRFBlocked, target)
	}
	port, convErr := strconv.Atoi(portStr)
	if convErr != nil || port < 1 || port > 65535 {
		return "", fmt.Errorf("%w: invalid port %q", ErrSSRFBlocked, portStr)
	}
	if host == "" {
		return "", fmt.Errorf("%w: missing host", ErrSSRFBlocked)
	}
	if err := validateProbeHost(host, allowPrivate); err != nil {
		return "", err
	}
	return net.JoinHostPort(host, portStr), nil
}

func validateProbeHost(host string, allowPrivate bool) error {
	if allowPrivate {
		return nil
	}

	if addr, err := netip.ParseAddr(host); err == nil {
		return validateAddr(addr)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	addrs, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err != nil {
		return fmt.Errorf("%w: resolve host %q: %v", ErrSSRFBlocked, host, err)
	}
	if len(addrs) == 0 {
		return fmt.Errorf("%w: host %q resolved to no addresses", ErrSSRFBlocked, host)
	}
	for _, addr := range addrs {
		if err := validateAddr(addr); err != nil {
			return err
		}
	}
	return nil
}

func validateAddr(addr netip.Addr) error {
	addr = addr.Unmap()
	if !addr.IsValid() {
		return fmt.Errorf("%w: invalid IP address", ErrSSRFBlocked)
	}
	if addr.IsLoopback() ||
		addr.IsPrivate() ||
		addr.IsLinkLocalUnicast() ||
		addr.IsLinkLocalMulticast() ||
		addr.IsMulticast() ||
		addr.IsInterfaceLocalMulticast() ||
		addr.IsUnspecified() {
		return fmt.Errorf("%w: disallowed IP address %s", ErrSSRFBlocked, addr.String())
	}
	if addr.Is4() {
		b := addr.As4()
		// Block 0.0.0.0/8 ("this network"), 100.64.0.0/10 (CGNAT), and limited broadcast.
		if b[0] == 0 || (b[0] == 100 && b[1] >= 64 && b[1] <= 127) || b == [4]byte{255, 255, 255, 255} {
			return fmt.Errorf("%w: disallowed IPv4 range %s", ErrSSRFBlocked, addr.String())
		}
	}
	return nil
}

// SafeHTTPClient returns an *http.Client that enforces SSRF protections at both
// dial time (net.Dialer.Control) and on HTTP redirects (CheckRedirect).
func SafeHTTPClient(timeout time.Duration, allowPrivate bool) *http.Client {
	if timeout <= 0 {
		timeout = defaultProbeTimeout
	}
	dialTimeout := timeout
	if dialTimeout > 10*time.Second {
		dialTimeout = 10 * time.Second
	}

	dialer := newSafeDialer(dialTimeout, allowPrivate)
	transport := &http.Transport{
		Proxy:               http.ProxyFromEnvironment,
		DialContext:         dialer.DialContext,
		ForceAttemptHTTP2:   true,
		MaxIdleConns:        32,
		IdleConnTimeout:     30 * time.Second,
		TLSHandshakeTimeout: dialTimeout,
	}

	return &http.Client{
		Timeout:   timeout,
		Transport: transport,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= maxRedirects {
				return fmt.Errorf("stopped after %d redirects", maxRedirects)
			}
			if _, err := ValidateProbeURL(req.URL.String(), allowPrivate); err != nil {
				return fmt.Errorf("redirect blocked: %w", err)
			}
			return nil
		},
	}
}

func newSafeDialer(timeout time.Duration, allowPrivate bool) *net.Dialer {
	return &net.Dialer{
		Timeout:   timeout,
		KeepAlive: 30 * time.Second,
		Control: func(_, address string, _ syscall.RawConn) error {
			if allowPrivate {
				return nil
			}
			host, _, err := net.SplitHostPort(address)
			if err != nil {
				host = address
			}
			addr, parseErr := netip.ParseAddr(host)
			if parseErr != nil {
				return fmt.Errorf("%w: invalid dialed IP %q", ErrSSRFBlocked, host)
			}
			return validateAddr(addr)
		},
	}
}
