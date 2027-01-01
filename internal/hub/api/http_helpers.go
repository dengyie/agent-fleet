package api

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path"
	"path/filepath"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const maxJSONBodyBytes = 1 << 20 // 1 MiB

func (s *Server) handleHealthz(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":      true,
		"version": s.buildInfo.Version,
	})
}

func (s *Server) handleAPINotFound(w http.ResponseWriter, _ *http.Request) {
	writeError(w, http.StatusNotFound, "not_found", "endpoint not found")
}

func (s *Server) handleStaticSPA(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed")
		return
	}
	if strings.HasPrefix(r.URL.Path, "/api/") {
		s.handleAPINotFound(w, r)
		return
	}
	if strings.Contains(r.URL.Path, `\`) || strings.Contains(r.URL.Path, "..") ||
		strings.Contains(r.URL.RawPath, `\`) || strings.Contains(r.URL.RawPath, "..") {
		http.NotFound(w, r)
		return
	}

	webDir := strings.TrimSpace(s.cfg.WebDir)
	if webDir == "" {
		http.NotFound(w, r)
		return
	}
	absWebDir, err := filepath.Abs(webDir)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	indexPath := filepath.Join(absWebDir, "index.html")
	if info, err := os.Stat(indexPath); err != nil || info.IsDir() {
		http.NotFound(w, r)
		return
	}

	cleanURLPath := path.Clean("/" + r.URL.Path)
	rel := strings.TrimPrefix(cleanURLPath, "/")

	if strings.HasPrefix(cleanURLPath, "/assets/") {
		assetPath, ok := resolveSafeWebFile(absWebDir, rel)
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
		http.ServeFile(w, r, assetPath)
		return
	}

	if rel != "" && rel != "." && rel != "index.html" {
		if candidate, ok := resolveSafeWebFile(absWebDir, rel); ok {
			http.ServeFile(w, r, candidate)
			return
		}
	}

	w.Header().Set("Cache-Control", "no-cache")
	http.ServeFile(w, r, indexPath)
}

func resolveSafeWebFile(absWebDir, rel string) (string, bool) {
	if rel == "" || strings.Contains(rel, `\`) || strings.Contains(rel, "..") {
		return "", false
	}
	candidate := filepath.Join(absWebDir, filepath.FromSlash(rel))
	absCandidate, err := filepath.Abs(candidate)
	if err != nil {
		return "", false
	}
	relCheck, err := filepath.Rel(absWebDir, absCandidate)
	if err != nil || relCheck == ".." || strings.HasPrefix(relCheck, ".."+string(filepath.Separator)) {
		return "", false
	}
	info, err := os.Stat(absCandidate)
	if err != nil || info.IsDir() {
		return "", false
	}
	return absCandidate, true
}

func (s *Server) baseURL(r *http.Request) string {
	if s.cfg.PublicURL != "" {
		return strings.TrimRight(s.cfg.PublicURL, "/")
	}
	trusted := s.isTrustedProxy(r)
	scheme := "http"
	if trusted {
		if proto := strings.TrimSpace(r.Header.Get("X-Forwarded-Proto")); proto != "" {
			scheme = strings.Split(proto, ",")[0]
			scheme = strings.TrimSpace(scheme)
		} else if r.TLS != nil {
			scheme = "https"
		}
	} else if r.TLS != nil {
		scheme = "https"
	}
	var host string
	if trusted {
		if fwd := strings.TrimSpace(r.Header.Get("X-Forwarded-Host")); fwd != "" {
			host = strings.TrimSpace(strings.Split(fwd, ",")[0])
		}
	}
	if host == "" {
		host = r.Host
	}
	if host == "" {
		host = "127.0.0.1:8790"
	}
	return scheme + "://" + host
}

func (s *Server) recordAudit(ctx context.Context, r *http.Request, actor *store.User, action, targetType, targetID string, detail any) {
	var actorID, actorName string
	if actor != nil {
		actorID = actor.ID
		actorName = actor.Username
	}
	var detailJSON json.RawMessage
	if detail != nil {
		if b, err := json.Marshal(detail); err == nil {
			detailJSON = b
		}
	}
	var addr string
	if r != nil {
		addr = s.requestClientIP(r)
	}
	_ = s.store.AppendAudit(ctx, store.AuditEntry{
		ActorID:    actorID,
		ActorName:  actorName,
		Action:     action,
		TargetType: targetType,
		TargetID:   targetID,
		Detail:     detailJSON,
		RemoteAddr: addr,
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]string{
		"error":   code,
		"message": message,
	})
}

func decodeJSON(r *http.Request, dst any) error {
	if r.Body == nil {
		return errors.New("empty request body")
	}
	dec := json.NewDecoder(io.LimitReader(r.Body, maxJSONBodyBytes))
	if err := dec.Decode(dst); err != nil {
		return err
	}
	return nil
}

func decodeOptionalJSON(r *http.Request, dst any) error {
	if r.Body == nil {
		return nil
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, maxJSONBodyBytes))
	if err != nil {
		return err
	}
	if len(strings.TrimSpace(string(raw))) == 0 {
		return nil
	}
	return json.Unmarshal(raw, dst)
}

func parseTrustedProxies(raw []string) []netip.Prefix {
	defaults := []string{"127.0.0.1/8", "::1/128"}
	out := make([]netip.Prefix, 0, len(defaults)+len(raw))
	for _, entry := range append(defaults, raw...) {
		trimmed := strings.TrimSpace(entry)
		if trimmed == "" {
			continue
		}
		if p, err := netip.ParsePrefix(trimmed); err == nil {
			out = append(out, p)
			continue
		}
		if addr, err := netip.ParseAddr(trimmed); err == nil {
			out = append(out, netip.PrefixFrom(addr.Unmap(), addr.Unmap().BitLen()))
		}
	}
	return out
}

func (s *Server) isTrustedProxy(r *http.Request) bool {
	if r == nil {
		return false
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	addr, err := netip.ParseAddr(strings.TrimSpace(host))
	if err != nil {
		return false
	}
	addr = addr.Unmap()
	proxies := s.trustedProxies
	if len(proxies) == 0 {
		return addr.IsLoopback()
	}
	for _, p := range proxies {
		if p.Contains(addr) {
			return true
		}
	}
	return false
}

func (s *Server) requestClientIP(r *http.Request) string {
	if s.isTrustedProxy(r) {
		if xff := strings.TrimSpace(r.Header.Get("X-Forwarded-For")); xff != "" {
			first := strings.TrimSpace(strings.Split(xff, ",")[0])
			if first != "" {
				return first
			}
		}
		if xri := strings.TrimSpace(r.Header.Get("X-Real-IP")); xri != "" {
			return xri
		}
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err == nil && host != "" {
		return host
	}
	return r.RemoteAddr
}

func clientIP(r *http.Request) string {
	if xff := strings.TrimSpace(r.Header.Get("X-Forwarded-For")); xff != "" {
		first := strings.TrimSpace(strings.Split(xff, ",")[0])
		if first != "" {
			return first
		}
	}
	if xri := strings.TrimSpace(r.Header.Get("X-Real-IP")); xri != "" {
		return xri
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err == nil && host != "" {
		return host
	}
	return r.RemoteAddr
}

func randomHex(nBytes int) (string, error) {
	buf := make([]byte, nBytes)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}
