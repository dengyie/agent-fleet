package api

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

var allowedReleaseTargets = map[string]string{
	"linux-amd64":   "agf-linux-amd64",
	"linux-arm64":   "agf-linux-arm64",
	"darwin-amd64":  "agf-darwin-amd64",
	"darwin-arm64":  "agf-darwin-arm64",
	"windows-amd64": "agf-windows-amd64.exe",
}

func (s *Server) resolveReleaseBinary(target string) (binPath string, filename string, size int64, sha256Hex string, info os.FileInfo, status int, code string, msg string) {
	filename, ok := allowedReleaseTargets[target]
	if !ok {
		return "", "", 0, "", nil, http.StatusBadRequest, "invalid_target", "unsupported release target"
	}
	releasesDir := strings.TrimSpace(s.cfg.ReleasesDir)
	if releasesDir == "" {
		return "", "", 0, "", nil, http.StatusNotFound, "release_not_found", "release binary not staged"
	}

	binPath = filepath.Join(releasesDir, filename)
	st, err := os.Stat(binPath)
	if err != nil || st.IsDir() {
		return "", "", 0, "", nil, http.StatusNotFound, "release_not_found", "release binary not staged"
	}

	modNano := st.ModTime().UnixNano()
	s.releaseHashMu.RLock()
	if cached, ok := s.releaseHashes[binPath]; ok && cached.size == st.Size() && cached.modTimeUnixNano == modNano {
		s.releaseHashMu.RUnlock()
		return binPath, filename, st.Size(), cached.sha256, st, http.StatusOK, "", ""
	}
	s.releaseHashMu.RUnlock()

	f, err := os.Open(binPath)
	if err != nil {
		return "", "", 0, "", nil, http.StatusInternalServerError, "internal_error", "failed to read release binary"
	}
	defer f.Close()

	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", "", 0, "", nil, http.StatusInternalServerError, "internal_error", "failed to hash release binary"
	}
	sumHex := hex.EncodeToString(h.Sum(nil))
	s.releaseHashMu.Lock()
	if s.releaseHashes == nil {
		s.releaseHashes = make(map[string]cachedReleaseHash)
	}
	s.releaseHashes[binPath] = cachedReleaseHash{
		size:            st.Size(),
		modTimeUnixNano: modNano,
		sha256:          sumHex,
	}
	s.releaseHashMu.Unlock()
	return binPath, filename, st.Size(), sumHex, st, http.StatusOK, "", ""
}

func (s *Server) handleReleaseManifest(w http.ResponseWriter, r *http.Request) {
	target := strings.TrimSpace(r.PathValue("target"))
	_, _, size, sha256Hex, info, status, code, msg := s.resolveReleaseBinary(target)
	if status != http.StatusOK {
		writeError(w, status, code, msg)
		return
	}

	version := s.buildInfo.Version
	if version == "" {
		version = "dev"
	}
	downloadPath := "/api/v1/releases/agf/" + target + "/binary"
	downloadURL := downloadPath
	if publicURL := strings.TrimRight(strings.TrimSpace(s.cfg.PublicURL), "/"); publicURL != "" {
		downloadURL = publicURL + downloadPath
	}
	// Keep the v1 signature so already-installed nodes can upgrade to the
	// URL-bound verifier. New nodes require v2 whenever it is present.
	canonical := fmt.Sprintf("%s|%s|%s|%d", version, target, sha256Hex, size)
	sig := ed25519.Sign(s.hubPrivKey, []byte(canonical))
	sigV2 := ed25519.Sign(s.hubPrivKey, []byte(canonical+"|"+downloadURL))

	manifest := protocol.ReleaseManifest{
		Version:     version,
		Target:      target,
		SHA256:      sha256Hex,
		DownloadURL: downloadURL,
		Signature:   base64.StdEncoding.EncodeToString(sig),
		SignatureV2: base64.StdEncoding.EncodeToString(sigV2),
		SizeBytes:   size,
		PublishedAt: info.ModTime().UTC(),
	}
	writeJSON(w, http.StatusOK, manifest)
}

func (s *Server) handleReleaseBinary(w http.ResponseWriter, r *http.Request) {
	target := strings.TrimSpace(r.PathValue("target"))
	binPath, filename, _, sha256Hex, _, status, code, msg := s.resolveReleaseBinary(target)
	if status != http.StatusOK {
		writeError(w, status, code, msg)
		return
	}

	w.Header().Set("X-Checksum-SHA256", sha256Hex)
	w.Header().Set("Content-Disposition", fmt.Sprintf("attachment; filename=%q", filename))
	w.Header().Set("Content-Type", "application/octet-stream")
	http.ServeFile(w, r, binPath)
}

func (s *Server) handleUpgradeNode(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	nodeID := strings.TrimSpace(r.PathValue("id"))
	if nodeID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return
	}
	node, err := s.store.GetNode(r.Context(), nodeID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load node")
		return
	}

	var req struct {
		Target string `json:"target"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	target := strings.TrimSpace(req.Target)
	if target == "" && node.Telemetry.OS != "" && node.Telemetry.Arch != "" {
		target = node.Telemetry.OS + "-" + node.Telemetry.Arch
	}
	if _, ok := allowedReleaseTargets[target]; !ok {
		writeError(w, http.StatusBadRequest, "invalid_target", "unsupported or missing release target")
		return
	}

	manifestURL := s.baseURL(r) + "/api/v1/releases/agf/" + target + "/manifest.json"
	argsBytes, _ := json.Marshal(map[string]any{
		"target":       target,
		"manifest_url": manifestURL,
	})
	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: uuid.NewString(),
		NodeID:      node.ID,
		Action:      "node.upgrade",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create upgrade command")
		return
	}

	dispatched := s.tryDispatchCommand(r, cmdRec)
	s.recordAudit(r.Context(), r, &p.User, "node.upgrade", "node", node.ID, map[string]any{
		"command_id": cmdRec.ID,
		"target":     target,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":           true,
		"command_id":   cmdRec.ID,
		"dispatched":   dispatched,
		"target":       target,
		"manifest_url": manifestURL,
	})
}
