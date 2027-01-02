package api

import (
	"errors"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const (
	webSessionTTL = 7 * 24 * time.Hour
	cliSessionTTL = 30 * 24 * time.Hour
	cliGrantTTL   = 5 * time.Minute
)

// dummyPasswordHash equalizes bcrypt verification time for unknown usernames.
var dummyPasswordHash = mustDummyPasswordHash()

func mustDummyPasswordHash() string {
	h, err := auth.HashPassword("agent-fleet-timing-guard-password")
	if err != nil {
		return ""
	}
	return h
}

type userDTO struct {
	ID          string `json:"id"`
	Username    string `json:"username"`
	DisplayName string `json:"display_name"`
	Role        string `json:"role"`
}

func toUserDTO(u store.User) userDTO {
	displayName := strings.TrimSpace(u.DisplayName)
	if displayName == "" {
		displayName = u.Username
	}
	return userDTO{
		ID:          u.ID,
		Username:    u.Username,
		DisplayName: displayName,
		Role:        u.Role,
	}
}

func (s *Server) handleAuthMe(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	count, err := s.store.CountUsers(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query user count")
		return
	}
	if count == 0 {
		writeJSON(w, http.StatusOK, map[string]any{
			"authenticated": false,
			"needs_setup":   true,
		})
		return
	}

	user, _, err := auth.ResolveSession(r.Context(), s.store, r)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to validate session")
		return
	}
	if user == nil {
		writeJSON(w, http.StatusOK, map[string]any{
			"authenticated": false,
			"needs_setup":   false,
		})
		return
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"authenticated": true,
		"needs_setup":   false,
		"user":          toUserDTO(*user),
	})
}

func (s *Server) handleAuthSetup(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	count, err := s.store.CountUsers(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query user count")
		return
	}
	if count > 0 {
		writeError(w, http.StatusConflict, "already_initialized", "admin account already exists")
		return
	}

	var req struct {
		Username    string `json:"username"`
		Password    string `json:"password"`
		DisplayName string `json:"display_name"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	username := strings.TrimSpace(req.Username)
	if username == "" || req.Password == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "username and password are required")
		return
	}

	hash, err := auth.HashPassword(req.Password)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_password", err.Error())
		return
	}

	user, err := s.store.CreateFirstAdminUser(r.Context(), store.User{
		Username:     username,
		DisplayName:  strings.TrimSpace(req.DisplayName),
		PasswordHash: hash,
		Role:         "admin",
	})
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "already_initialized", "user already exists")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create admin user")
		return
	}

	if err := s.issueWebSession(w, r, user); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create session")
		return
	}
	s.recordAudit(r.Context(), r, &user, "auth.setup", "user", user.ID, nil)

	writeJSON(w, http.StatusOK, map[string]any{
		"user": toUserDTO(user),
	})
}

func (s *Server) handleAuthLogin(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)
	if !s.allowRateLimited(r, "auth_login", 30, time.Minute) {
		w.Header().Set("Retry-After", "60")
		writeError(w, http.StatusTooManyRequests, "rate_limited", "too many login attempts, please retry later")
		return
	}

	var req struct {
		Username string `json:"username"`
		Password string `json:"password"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	username := strings.TrimSpace(req.Username)
	if username == "" || req.Password == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "username and password are required")
		return
	}

	user, err := s.store.GetUserByUsername(r.Context(), username)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			if dummyPasswordHash != "" {
				_ = auth.VerifyPassword(dummyPasswordHash, req.Password)
			}
			writeError(w, http.StatusUnauthorized, "invalid_credentials", "invalid username or password")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to look up user")
		return
	}
	if user.Disabled || !auth.VerifyPassword(user.PasswordHash, req.Password) {
		writeError(w, http.StatusUnauthorized, "invalid_credentials", "invalid username or password")
		return
	}

	if auth.NeedsRehash(user.PasswordHash) {
		if newHash, hashErr := auth.HashPassword(req.Password); hashErr != nil {
			s.logger.Warn("failed to rehash legacy password", "user_id", user.ID, "err", hashErr)
		} else if persistErr := s.store.UpdateUserPassword(r.Context(), user.ID, newHash); persistErr != nil {
			s.logger.Warn("failed to persist rehashed password", "user_id", user.ID, "err", persistErr)
		} else {
			user.PasswordHash = newHash
		}
	}

	if err := s.issueWebSession(w, r, user); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create session")
		return
	}
	s.recordAudit(r.Context(), r, &user, "auth.login", "user", user.ID, nil)

	writeJSON(w, http.StatusOK, map[string]any{
		"user": toUserDTO(user),
	})
}

func (s *Server) handleAuthLogout(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	user, sess, err := auth.ResolveSession(r.Context(), s.store, r)
	if err == nil && sess != nil {
		_ = s.store.DeleteUserSession(r.Context(), sess.ID)
		s.recordAudit(r.Context(), r, user, "auth.logout", "user_session", sess.ID, nil)
	}

	auth.ClearSessionCookie(w, s.cfg.CookieSecure)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) issueWebSession(w http.ResponseWriter, r *http.Request, user store.User) error {
	rawToken, err := auth.GenerateToken(32)
	if err != nil {
		return err
	}
	now := time.Now().UTC()
	expiresAt := now.Add(webSessionTTL)
	_, err = s.store.CreateUserSession(r.Context(), store.UserSession{
		UserID:     user.ID,
		TokenHash:  auth.HashToken(rawToken),
		UserAgent:  r.UserAgent(),
		RemoteAddr: s.requestClientIP(r),
		ExpiresAt:  expiresAt,
		CreatedAt:  now,
		LastSeenAt: now,
	})
	if err != nil {
		return err
	}
	auth.SetSessionCookie(w, rawToken, expiresAt, s.cfg.CookieSecure)
	return nil
}

func (s *Server) handleCLIStart(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)
	if !s.allowRateLimited(r, "cli_start", 30, time.Minute) {
		w.Header().Set("Retry-After", "60")
		writeError(w, http.StatusTooManyRequests, "rate_limited", "too many CLI auth requests, please retry later")
		return
	}

	var req struct {
		DeviceSecret string `json:"device_secret"`
		Label        string `json:"label"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	secret := strings.TrimSpace(req.DeviceSecret)
	if secret == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "device_secret is required")
		return
	}

	now := time.Now().UTC()
	grant, err := s.store.StartCLIGrant(r.Context(), store.CLIAuthGrant{
		SecretHash: auth.HashToken(secret),
		Label:      strings.TrimSpace(req.Label),
		ExpiresAt:  now.Add(cliGrantTTL),
		CreatedAt:  now,
	})
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", "device_secret already registered")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create cli auth grant")
		return
	}

	verificationURI := s.baseURL(r) + "/cli-authorize?grant=" + url.QueryEscape(grant.GrantID)
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":               true,
		"expires_in":       int(cliGrantTTL.Seconds()),
		"interval":         2,
		"verification_uri": verificationURI,
	})
}

func (s *Server) handleCLIOptions(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	grantID := strings.TrimSpace(r.URL.Query().Get("grant"))
	if grantID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "grant query parameter is required")
		return
	}

	grant, err := s.store.GetCLIGrantByGrant(r.Context(), grantID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "cli auth grant not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load cli auth grant")
		return
	}
	if grant.Status != "pending" || !grant.ExpiresAt.After(time.Now().UTC()) {
		writeError(w, http.StatusGone, "grant_unavailable", "cli auth grant is no longer pending or has expired")
		return
	}

	users, err := s.store.ListUsers(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list users")
		return
	}

	accounts := make([]userDTO, 0, len(users))
	for _, u := range users {
		if u.Disabled {
			continue
		}
		if p.User.Role != "admin" && u.ID != p.User.ID {
			continue
		}
		accounts = append(accounts, toUserDTO(u))
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":       true,
		"grant":    grant.GrantID,
		"accounts": accounts,
	})
}

func (s *Server) handleCLIApprove(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Grant  string `json:"grant"`
		UserID string `json:"user_id"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.Grant = strings.TrimSpace(req.Grant)
	req.UserID = strings.TrimSpace(req.UserID)
	if req.Grant == "" || req.UserID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "grant and user_id are required")
		return
	}

	if p.User.Role != "admin" && req.UserID != p.User.ID {
		writeError(w, http.StatusForbidden, "forbidden", "cannot approve cli auth for another user")
		return
	}

	targetUser, err := s.store.GetUserByID(r.Context(), req.UserID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "target user not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to look up target user")
		return
	}
	if targetUser.Disabled {
		writeError(w, http.StatusBadRequest, "user_disabled", "target user is disabled")
		return
	}

	grant, err := s.store.GetCLIGrantByGrant(r.Context(), req.Grant)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "cli auth grant not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load cli auth grant")
		return
	}

	now := time.Now().UTC()
	var enc []byte
	if s.keyRing != nil {
		enc, err = s.keyRing.Encrypt([]byte(grant.SecretHash), grant.GrantID)
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to seal grant metadata")
			return
		}
	}

	if err := s.store.ApproveCLIGrant(r.Context(), grant.GrantID, targetUser.ID, enc, now); err != nil {
		if errors.Is(err, store.ErrGrantUnavailable) {
			writeError(w, http.StatusConflict, "grant_unavailable", "cli auth grant is not pending or has expired")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to approve cli auth grant")
		return
	}

	// Store a UserSession keyed by the grant's secret_hash so `Cookie: af_session=<device_secret>` authenticates immediately.
	if _, err := s.store.CreateUserSession(r.Context(), store.UserSession{
		UserID:     targetUser.ID,
		TokenHash:  grant.SecretHash,
		UserAgent:  "agf-cli",
		RemoteAddr: s.requestClientIP(r),
		ExpiresAt:  now.Add(cliSessionTTL),
		CreatedAt:  now,
		LastSeenAt: now,
	}); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create cli session")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "auth.cli_approve", "cli_auth_grant", grant.GrantID, map[string]string{
		"target_user_id": targetUser.ID,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":    true,
		"state": "authorized",
	})
}

func (s *Server) handleCLIPoll(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	var req struct {
		DeviceSecret string `json:"device_secret"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	secret := strings.TrimSpace(req.DeviceSecret)
	if secret == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "device_secret is required")
		return
	}

	grant, err := s.store.GetCLIGrantBySecretHash(r.Context(), auth.HashToken(secret))
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "cli auth grant not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load cli auth grant")
		return
	}

	switch grant.Status {
	case "approved":
		user, err := s.store.GetUserByID(r.Context(), grant.UserID)
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to load authorized user")
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":    true,
			"state": "authorized",
			"user":  toUserDTO(user),
		})
	case "cancelled", "revoked":
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":    true,
			"state": "revoked",
		})
	case "pending":
		if !grant.ExpiresAt.After(time.Now().UTC()) {
			writeJSON(w, http.StatusOK, map[string]any{
				"ok":    true,
				"state": "expired",
			})
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":    true,
			"state": "pending",
		})
	default:
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":    true,
			"state": grant.Status,
		})
	}
}

func (s *Server) handleCLICancel(w http.ResponseWriter, r *http.Request) {
	auth.SetNoStore(w)

	var req struct {
		DeviceSecret string `json:"device_secret"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	secret := strings.TrimSpace(req.DeviceSecret)
	if secret == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "device_secret is required")
		return
	}

	secretHash := auth.HashToken(secret)
	if grant, err := s.store.GetCLIGrantBySecretHash(r.Context(), secretHash); err == nil {
		if grant.Status == "pending" {
			_ = s.store.CancelCLIGrant(r.Context(), grant.GrantID)
		}
	}
	if sess, err := s.store.GetUserSessionByTokenHash(r.Context(), secretHash); err == nil {
		_ = s.store.DeleteUserSession(r.Context(), sess.ID)
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":    true,
		"state": "revoked",
	})
}
