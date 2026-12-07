package auth

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const SessionCookieName = "af_session"

type contextKey int

const (
	principalKey contextKey = iota + 1
)

// Principal represents the authenticated user and session attached to a request context.
type Principal struct {
	User      store.User
	SessionID string
	APIKey    *store.APIKeyRecord
}

// WithPrincipal stores the authenticated Principal in ctx.
func WithPrincipal(ctx context.Context, user store.User, sessionID string) context.Context {
	return context.WithValue(ctx, principalKey, Principal{
		User:      user,
		SessionID: sessionID,
	})
}

func withAPIKeyPrincipal(ctx context.Context, user store.User, key store.APIKeyRecord) context.Context {
	keyCopy := key
	return context.WithValue(ctx, principalKey, Principal{
		User:      user,
		SessionID: "apikey:" + key.ID,
		APIKey:    &keyCopy,
	})
}

// PrincipalFromContext retrieves the authenticated Principal from ctx.
func PrincipalFromContext(ctx context.Context) (Principal, bool) {
	p, ok := ctx.Value(principalKey).(Principal)
	return p, ok
}

// SetNoStore sets Cache-Control: no-store on sensitive auth responses.
func SetNoStore(w http.ResponseWriter) {
	w.Header().Set("Cache-Control", "no-store")
}

// SetSessionCookie writes the af_session HttpOnly cookie to the response.
func SetSessionCookie(w http.ResponseWriter, rawToken string, expiresAt time.Time, secure bool) {
	http.SetCookie(w, &http.Cookie{
		Name:     SessionCookieName,
		Value:    rawToken,
		Path:     "/",
		Expires:  expiresAt.UTC(),
		HttpOnly: true,
		Secure:   secure,
		SameSite: http.SameSiteLaxMode,
	})
}

// ClearSessionCookie expires the af_session cookie immediately.
func ClearSessionCookie(w http.ResponseWriter, secure bool) {
	http.SetCookie(w, &http.Cookie{
		Name:     SessionCookieName,
		Value:    "",
		Path:     "/",
		MaxAge:   -1,
		Expires:  time.Unix(0, 0).UTC(),
		HttpOnly: true,
		Secure:   secure,
		SameSite: http.SameSiteLaxMode,
	})
}

// ResolveSession validates the af_session cookie against the store.
// It returns nil user/session when unauthenticated, expired, or disabled.
func ResolveSession(ctx context.Context, st *store.Store, r *http.Request) (*store.User, *store.UserSession, error) {
	c, err := r.Cookie(SessionCookieName)
	if err != nil {
		if errors.Is(err, http.ErrNoCookie) {
			return nil, nil, nil
		}
		return nil, nil, err
	}
	rawToken := strings.TrimSpace(c.Value)
	if rawToken == "" {
		return nil, nil, nil
	}

	sess, err := st.GetUserSessionByTokenHash(ctx, HashToken(rawToken))
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return nil, nil, nil
		}
		return nil, nil, err
	}

	if !sess.ExpiresAt.After(time.Now().UTC()) {
		_ = st.DeleteUserSession(ctx, sess.ID)
		return nil, nil, nil
	}

	user, err := st.GetUserByID(ctx, sess.UserID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return nil, nil, nil
		}
		return nil, nil, err
	}
	if user.Disabled {
		return nil, nil, nil
	}

	return &user, &sess, nil
}

// RequireAuth returns middleware that rejects unauthenticated requests with 401 JSON.
// It supports Bearer API keys ("af_...") with scope enforcement as well as af_session cookies.
func RequireAuth(st *store.Store) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if token, hasBearer := bearerToken(r); hasBearer && strings.HasPrefix(token, "af_") {
				rec, user, err := st.AuthenticateAPIKey(r.Context(), token)
				if err != nil {
					if errors.Is(err, store.ErrNotFound) {
						writeAuthError(w, http.StatusUnauthorized, "unauthorized", "invalid or revoked api key")
						return
					}
					writeAuthError(w, http.StatusInternalServerError, "internal_error", "failed to authenticate api key")
					return
				}
				if !apiKeyAllowsPath(rec.Scopes, r.URL.Path) {
					writeAuthError(w, http.StatusForbidden, "insufficient_scope", "api key scope does not permit this endpoint")
					return
				}
				ctx := withAPIKeyPrincipal(r.Context(), user, rec)
				next.ServeHTTP(w, r.WithContext(ctx))
				return
			}

			user, sess, err := ResolveSession(r.Context(), st, r)
			if err != nil {
				writeAuthError(w, http.StatusInternalServerError, "internal_error", "failed to validate session")
				return
			}
			if user == nil || sess == nil {
				writeAuthError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
				return
			}
			ctx := WithPrincipal(r.Context(), *user, sess.ID)
			next.ServeHTTP(w, r.WithContext(ctx))
		})
	}
}

func bearerToken(r *http.Request) (string, bool) {
	hdr := strings.TrimSpace(r.Header.Get("Authorization"))
	if len(hdr) < 7 || !strings.EqualFold(hdr[:7], "Bearer ") {
		return "", false
	}
	tok := strings.TrimSpace(hdr[7:])
	if tok == "" {
		return "", false
	}
	return tok, true
}

func apiKeyAllowsPath(scopes []string, reqPath string) bool {
	for _, sc := range scopes {
		norm := strings.ToLower(strings.TrimSpace(sc))
		if norm == "*" || norm == "all" {
			return true
		}
		if norm == "mcp" && reqPath == "/api/v1/mcp" {
			return true
		}
	}
	return false
}

// RequireAdmin returns middleware that enforces role == "admin" on an authenticated request.
func RequireAdmin(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p, ok := PrincipalFromContext(r.Context())
		if !ok {
			writeAuthError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
			return
		}
		if p.User.Role != "admin" {
			writeAuthError(w, http.StatusForbidden, "forbidden", "admin role required")
			return
		}
		next.ServeHTTP(w, r)
	})
}

func writeAuthError(w http.ResponseWriter, status int, code, msg string) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]string{
		"error":   code,
		"message": msg,
	})
}
