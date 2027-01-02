package store

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
)

type User struct {
	ID           string    `json:"id"`
	Username     string    `json:"username"`
	DisplayName  string    `json:"display_name,omitempty"`
	PasswordHash string    `json:"-"`
	Role         string    `json:"role"`
	Disabled     bool      `json:"disabled"`
	CreatedAt    time.Time `json:"created_at"`
	UpdatedAt    time.Time `json:"updated_at"`
}

type APIKeyRecord struct {
	ID         string     `json:"id"`
	UserID     string     `json:"user_id"`
	Name       string     `json:"name"`
	Prefix     string     `json:"prefix"`
	KeyHash    string     `json:"-"`
	Scopes     []string   `json:"scopes"`
	LastUsedAt *time.Time `json:"last_used_at,omitempty"`
	CreatedAt  time.Time  `json:"created_at"`
	RevokedAt  *time.Time `json:"revoked_at,omitempty"`
}

type UserSession struct {
	ID         string    `json:"id"`
	UserID     string    `json:"user_id"`
	TokenHash  string    `json:"-"`
	UserAgent  string    `json:"user_agent,omitempty"`
	RemoteAddr string    `json:"remote_addr,omitempty"`
	ExpiresAt  time.Time `json:"expires_at"`
	CreatedAt  time.Time `json:"created_at"`
	LastSeenAt time.Time `json:"last_seen_at"`
}

type CLIAuthGrant struct {
	GrantID          string     `json:"grant_id"`
	SecretHash       string     `json:"-"`
	Label            string     `json:"label"`
	Status           string     `json:"status"`
	UserID           string     `json:"user_id,omitempty"`
	ApprovedTokenEnc []byte     `json:"-"`
	ExpiresAt        time.Time  `json:"expires_at"`
	ApprovedAt       *time.Time `json:"approved_at,omitempty"`
	CreatedAt        time.Time  `json:"created_at"`
}

func (s *Store) CountUsers(ctx context.Context) (int64, error) {
	var count int64
	if err := s.reader.QueryRowContext(ctx, "SELECT COUNT(*) FROM users").Scan(&count); err != nil {
		return 0, fmt.Errorf("count users: %w", err)
	}
	return count, nil
}

func (s *Store) CreateUser(ctx context.Context, u User) (User, error) {
	now := time.Now().UTC()
	if u.ID == "" {
		u.ID = uuid.NewString()
	}
	if u.Role == "" {
		u.Role = "admin"
	}
	if u.CreatedAt.IsZero() {
		u.CreatedAt = now
	}
	if u.UpdatedAt.IsZero() {
		u.UpdatedAt = u.CreatedAt
	}

	disabled := 0
	if u.Disabled {
		disabled = 1
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO users (id, username, display_name, password_hash, role, disabled, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		u.ID, u.Username, u.DisplayName, u.PasswordHash, u.Role, disabled, formatTime(u.CreatedAt), formatTime(u.UpdatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return User{}, fmt.Errorf("%w: username %q already exists", ErrConflict, u.Username)
		}
		return User{}, fmt.Errorf("create user: %w", err)
	}
	return u, nil
}

// CreateFirstAdminUser atomically verifies that no users exist and inserts the
// initial admin account, preventing concurrent setup races.
func (s *Store) CreateFirstAdminUser(ctx context.Context, u User) (User, error) {
	now := time.Now().UTC()
	if u.ID == "" {
		u.ID = uuid.NewString()
	}
	u.Role = "admin"
	u.Disabled = false
	if u.CreatedAt.IsZero() {
		u.CreatedAt = now
	}
	if u.UpdatedAt.IsZero() {
		u.UpdatedAt = u.CreatedAt
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return User{}, fmt.Errorf("begin create first admin: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var count int64
	if err := tx.QueryRowContext(ctx, "SELECT COUNT(*) FROM users").Scan(&count); err != nil {
		return User{}, fmt.Errorf("count users for setup: %w", err)
	}
	if count > 0 {
		return User{}, fmt.Errorf("%w: admin account already exists", ErrConflict)
	}

	if _, err := tx.ExecContext(ctx,
		`INSERT INTO users (id, username, display_name, password_hash, role, disabled, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, 0, ?, ?)`,
		u.ID, u.Username, u.DisplayName, u.PasswordHash, u.Role, formatTime(u.CreatedAt), formatTime(u.UpdatedAt),
	); err != nil {
		if isUniqueConstraintErr(err) {
			return User{}, fmt.Errorf("%w: username %q already exists", ErrConflict, u.Username)
		}
		return User{}, fmt.Errorf("create first admin user: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return User{}, fmt.Errorf("commit create first admin: %w", err)
	}
	return u, nil
}

func scanUser(row interface{ Scan(...any) error }) (User, error) {
	var (
		u         User
		disabled  int
		createdAt string
		updatedAt string
	)
	if err := row.Scan(&u.ID, &u.Username, &u.DisplayName, &u.PasswordHash, &u.Role, &disabled, &createdAt, &updatedAt); err != nil {
		return User{}, err
	}
	u.Disabled = disabled != 0
	var err error
	if u.CreatedAt, err = parseTime(createdAt); err != nil {
		return User{}, err
	}
	if u.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return User{}, err
	}
	return u, nil
}

func (s *Store) GetUserByUsername(ctx context.Context, username string) (User, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, username, display_name, password_hash, role, disabled, created_at, updated_at
		 FROM users WHERE username = ?`, username,
	)
	u, err := scanUser(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return User{}, ErrNotFound
		}
		return User{}, fmt.Errorf("get user by username: %w", err)
	}
	return u, nil
}

func (s *Store) GetUserByID(ctx context.Context, id string) (User, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, username, display_name, password_hash, role, disabled, created_at, updated_at
		 FROM users WHERE id = ?`, id,
	)
	u, err := scanUser(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return User{}, ErrNotFound
		}
		return User{}, fmt.Errorf("get user by id: %w", err)
	}
	return u, nil
}

func (s *Store) ListUsers(ctx context.Context) ([]User, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, username, display_name, password_hash, role, disabled, created_at, updated_at
		 FROM users ORDER BY created_at ASC`,
	)
	if err != nil {
		return nil, fmt.Errorf("list users: %w", err)
	}
	defer rows.Close()

	var out []User
	for rows.Next() {
		u, err := scanUser(rows)
		if err != nil {
			return nil, fmt.Errorf("scan user: %w", err)
		}
		out = append(out, u)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate users: %w", err)
	}
	return out, nil
}

func (s *Store) UpdateUserPassword(ctx context.Context, id, passwordHash string) error {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?`,
		passwordHash, now, id,
	)
	if err != nil {
		return fmt.Errorf("update user password: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update user password rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// SetUserDisabled changes an operator's disabled state. Session use cases use
// this recheck to prevent an already-authenticated request from admitting work
// after the account has been revoked.
func (s *Store) SetUserDisabled(ctx context.Context, id string, disabled bool) error {
	n := 0
	if disabled {
		n = 1
	}
	res, err := s.writer.ExecContext(ctx, `UPDATE users SET disabled = ?, updated_at = ? WHERE id = ?`, n, formatTime(time.Now().UTC()), id)
	if err != nil {
		return fmt.Errorf("set user disabled: %w", err)
	}
	rows, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("set user disabled rows: %w", err)
	}
	if rows == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *Store) CreateUserSession(ctx context.Context, sess UserSession) (UserSession, error) {
	now := time.Now().UTC()
	if sess.ID == "" {
		sess.ID = uuid.NewString()
	}
	if sess.CreatedAt.IsZero() {
		sess.CreatedAt = now
	}
	if sess.LastSeenAt.IsZero() {
		sess.LastSeenAt = sess.CreatedAt
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO user_sessions (id, user_id, token_hash, user_agent, remote_addr, expires_at, created_at, last_seen_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		sess.ID, sess.UserID, sess.TokenHash, sess.UserAgent, sess.RemoteAddr,
		formatTime(sess.ExpiresAt), formatTime(sess.CreatedAt), formatTime(sess.LastSeenAt),
	)
	if err != nil {
		return UserSession{}, fmt.Errorf("create user session: %w", err)
	}
	return sess, nil
}

func (s *Store) GetUserSessionByTokenHash(ctx context.Context, tokenHash string) (UserSession, error) {
	var (
		sess       UserSession
		expiresAt  string
		createdAt  string
		lastSeenAt string
	)
	err := s.reader.QueryRowContext(ctx,
		`SELECT id, user_id, token_hash, user_agent, remote_addr, expires_at, created_at, last_seen_at
		 FROM user_sessions WHERE token_hash = ?`, tokenHash,
	).Scan(&sess.ID, &sess.UserID, &sess.TokenHash, &sess.UserAgent, &sess.RemoteAddr, &expiresAt, &createdAt, &lastSeenAt)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return UserSession{}, ErrNotFound
		}
		return UserSession{}, fmt.Errorf("get user session: %w", err)
	}
	if sess.ExpiresAt, err = parseTime(expiresAt); err != nil {
		return UserSession{}, err
	}
	if sess.CreatedAt, err = parseTime(createdAt); err != nil {
		return UserSession{}, err
	}
	if sess.LastSeenAt, err = parseTime(lastSeenAt); err != nil {
		return UserSession{}, err
	}
	return sess, nil
}

// GetUserSessionWithUser fetches a user session and its owning user in a single JOIN query.
func (s *Store) GetUserSessionWithUser(ctx context.Context, tokenHash string) (UserSession, User, error) {
	var (
		sess          UserSession
		expiresAt     string
		createdAt     string
		lastSeenAt    string
		u             User
		disabled      int
		userCreatedAt string
		userUpdatedAt string
	)
	err := s.reader.QueryRowContext(ctx,
		`SELECT s.id, s.user_id, s.token_hash, s.user_agent, s.remote_addr, s.expires_at, s.created_at, s.last_seen_at,
		        u.id, u.username, u.display_name, u.password_hash, u.role, u.disabled, u.created_at, u.updated_at
		 FROM user_sessions s
		 JOIN users u ON u.id = s.user_id
		 WHERE s.token_hash = ?`, tokenHash,
	).Scan(
		&sess.ID, &sess.UserID, &sess.TokenHash, &sess.UserAgent, &sess.RemoteAddr, &expiresAt, &createdAt, &lastSeenAt,
		&u.ID, &u.Username, &u.DisplayName, &u.PasswordHash, &u.Role, &disabled, &userCreatedAt, &userUpdatedAt,
	)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return UserSession{}, User{}, ErrNotFound
		}
		return UserSession{}, User{}, fmt.Errorf("get user session with user: %w", err)
	}
	if sess.ExpiresAt, err = parseTime(expiresAt); err != nil {
		return UserSession{}, User{}, err
	}
	if sess.CreatedAt, err = parseTime(createdAt); err != nil {
		return UserSession{}, User{}, err
	}
	if sess.LastSeenAt, err = parseTime(lastSeenAt); err != nil {
		return UserSession{}, User{}, err
	}
	u.Disabled = disabled != 0
	if u.CreatedAt, err = parseTime(userCreatedAt); err != nil {
		return UserSession{}, User{}, err
	}
	if u.UpdatedAt, err = parseTime(userUpdatedAt); err != nil {
		return UserSession{}, User{}, err
	}
	return sess, u, nil
}

func (s *Store) DeleteUserSession(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM user_sessions WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete user session: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete user session rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *Store) DeleteExpiredUserSessions(ctx context.Context, now time.Time) (int64, error) {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM user_sessions WHERE expires_at <= ?`, formatTime(now))
	if err != nil {
		return 0, fmt.Errorf("delete expired user sessions: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("expired user sessions rows: %w", err)
	}
	return n, nil
}

func (s *Store) StartCLIGrant(ctx context.Context, grant CLIAuthGrant) (CLIAuthGrant, error) {
	now := time.Now().UTC()
	if grant.GrantID == "" {
		grant.GrantID = uuid.NewString()
	}
	if grant.Status == "" {
		grant.Status = "pending"
	}
	if grant.CreatedAt.IsZero() {
		grant.CreatedAt = now
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO cli_auth_grants (grant_id, secret_hash, label, status, user_id, approved_token_enc, expires_at, approved_at, created_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		grant.GrantID, grant.SecretHash, grant.Label, grant.Status, nullString(grant.UserID),
		grant.ApprovedTokenEnc, formatTime(grant.ExpiresAt), formatNullTime(grant.ApprovedAt), formatTime(grant.CreatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return CLIAuthGrant{}, fmt.Errorf("%w: duplicate grant or secret", ErrConflict)
		}
		return CLIAuthGrant{}, fmt.Errorf("start cli grant: %w", err)
	}
	return grant, nil
}

func scanCLIGrant(row interface{ Scan(...any) error }) (CLIAuthGrant, error) {
	var (
		g          CLIAuthGrant
		userID     sql.NullString
		expiresAt  string
		approvedAt sql.NullString
		createdAt  string
	)
	if err := row.Scan(
		&g.GrantID, &g.SecretHash, &g.Label, &g.Status, &userID,
		&g.ApprovedTokenEnc, &expiresAt, &approvedAt, &createdAt,
	); err != nil {
		return CLIAuthGrant{}, err
	}
	g.UserID = userID.String
	var err error
	if g.ExpiresAt, err = parseTime(expiresAt); err != nil {
		return CLIAuthGrant{}, err
	}
	if g.ApprovedAt, err = parseNullTime(approvedAt); err != nil {
		return CLIAuthGrant{}, err
	}
	if g.CreatedAt, err = parseTime(createdAt); err != nil {
		return CLIAuthGrant{}, err
	}
	return g, nil
}

func (s *Store) GetCLIGrantByGrant(ctx context.Context, grantID string) (CLIAuthGrant, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT grant_id, secret_hash, label, status, user_id, approved_token_enc, expires_at, approved_at, created_at
		 FROM cli_auth_grants WHERE grant_id = ?`, grantID,
	)
	g, err := scanCLIGrant(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return CLIAuthGrant{}, ErrNotFound
		}
		return CLIAuthGrant{}, fmt.Errorf("get cli grant: %w", err)
	}
	return g, nil
}

func (s *Store) GetCLIGrantBySecretHash(ctx context.Context, secretHash string) (CLIAuthGrant, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT grant_id, secret_hash, label, status, user_id, approved_token_enc, expires_at, approved_at, created_at
		 FROM cli_auth_grants WHERE secret_hash = ?`, secretHash,
	)
	g, err := scanCLIGrant(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return CLIAuthGrant{}, ErrNotFound
		}
		return CLIAuthGrant{}, fmt.Errorf("get cli grant by secret hash: %w", err)
	}
	return g, nil
}

func (s *Store) ApproveCLIGrant(ctx context.Context, grantID, userID string, approvedTokenEnc []byte, now time.Time) error {
	res, err := s.writer.ExecContext(ctx,
		`UPDATE cli_auth_grants
		 SET status = 'approved', user_id = ?, approved_token_enc = ?, approved_at = ?
		 WHERE grant_id = ? AND status = 'pending' AND expires_at > ?`,
		nullString(userID), approvedTokenEnc, formatTime(now), grantID, formatTime(now),
	)
	if err != nil {
		return fmt.Errorf("approve cli grant: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("approve cli grant rows: %w", err)
	}
	if n == 0 {
		return ErrGrantUnavailable
	}
	return nil
}

func (s *Store) CancelCLIGrant(ctx context.Context, grantID string) error {
	res, err := s.writer.ExecContext(ctx,
		`UPDATE cli_auth_grants SET status = 'cancelled' WHERE grant_id = ? AND status = 'pending'`,
		grantID,
	)
	if err != nil {
		return fmt.Errorf("cancel cli grant: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("cancel cli grant rows: %w", err)
	}
	if n == 0 {
		return ErrGrantUnavailable
	}
	return nil
}

func hashAPIKey(rawToken string) string {
	sum := sha256.Sum256([]byte(rawToken))
	return hex.EncodeToString(sum[:])
}

// CreateAPIKey generates a new scoped API key for userID and returns the persisted record and one-time raw token.
func (s *Store) CreateAPIKey(ctx context.Context, userID, name string, scopes []string) (APIKeyRecord, string, error) {
	userID = strings.TrimSpace(userID)
	name = strings.TrimSpace(name)
	if userID == "" {
		return APIKeyRecord{}, "", errors.New("user_id must not be empty")
	}
	if name == "" {
		return APIKeyRecord{}, "", errors.New("api key name must not be empty")
	}
	if len(scopes) == 0 {
		scopes = []string{"mcp"}
	}
	scopesJSON, err := marshalStringSlice(scopes)
	if err != nil {
		return APIKeyRecord{}, "", fmt.Errorf("marshal api key scopes: %w", err)
	}

	buf := make([]byte, 24)
	if _, err := rand.Read(buf); err != nil {
		return APIKeyRecord{}, "", fmt.Errorf("generate api key: %w", err)
	}
	rawToken := "af_" + hex.EncodeToString(buf)
	prefix := rawToken[:11]
	keyHash := hashAPIKey(rawToken)
	now := time.Now().UTC()

	rec := APIKeyRecord{
		ID:        uuid.NewString(),
		UserID:    userID,
		Name:      name,
		Prefix:    prefix,
		KeyHash:   keyHash,
		Scopes:    append([]string(nil), scopes...),
		CreatedAt: now,
	}

	if _, err := s.writer.ExecContext(ctx,
		`INSERT INTO api_keys (id, user_id, name, prefix, key_hash, scopes_json, last_used_at, created_at, revoked_at)
		 VALUES (?, ?, ?, ?, ?, ?, NULL, ?, NULL)`,
		rec.ID, rec.UserID, rec.Name, rec.Prefix, rec.KeyHash, scopesJSON, formatTime(rec.CreatedAt),
	); err != nil {
		return APIKeyRecord{}, "", fmt.Errorf("create api key: %w", err)
	}
	return rec, rawToken, nil
}

func scanAPIKey(row interface{ Scan(...any) error }) (APIKeyRecord, error) {
	var (
		rec        APIKeyRecord
		scopesJSON string
		lastUsedAt sql.NullString
		createdAt  string
		revokedAt  sql.NullString
	)
	if err := row.Scan(
		&rec.ID, &rec.UserID, &rec.Name, &rec.Prefix, &rec.KeyHash,
		&scopesJSON, &lastUsedAt, &createdAt, &revokedAt,
	); err != nil {
		return APIKeyRecord{}, err
	}
	var err error
	if rec.Scopes, err = unmarshalStringSlice(scopesJSON); err != nil {
		return APIKeyRecord{}, fmt.Errorf("unmarshal api key scopes: %w", err)
	}
	if rec.LastUsedAt, err = parseNullTime(lastUsedAt); err != nil {
		return APIKeyRecord{}, err
	}
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return APIKeyRecord{}, err
	}
	if rec.RevokedAt, err = parseNullTime(revokedAt); err != nil {
		return APIKeyRecord{}, err
	}
	return rec, nil
}

// ListAPIKeys lists API keys, optionally scoped to userID, ordered newest first.
func (s *Store) ListAPIKeys(ctx context.Context, userID string) ([]APIKeyRecord, error) {
	query := `SELECT id, user_id, name, prefix, key_hash, scopes_json, last_used_at, created_at, revoked_at
	          FROM api_keys`
	var args []any
	if strings.TrimSpace(userID) != "" {
		query += ` WHERE user_id = ?`
		args = append(args, userID)
	}
	query += ` ORDER BY created_at DESC`

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list api keys: %w", err)
	}
	defer rows.Close()

	var out []APIKeyRecord
	for rows.Next() {
		rec, err := scanAPIKey(rows)
		if err != nil {
			return nil, fmt.Errorf("scan api key: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate api keys: %w", err)
	}
	return out, nil
}

// RevokeAPIKey marks an API key as revoked, enforcing userID ownership unless isAdmin is true.
func (s *Store) RevokeAPIKey(ctx context.Context, id, userID string, isAdmin bool) error {
	now := formatTime(time.Now().UTC())
	query := `UPDATE api_keys SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ?`
	args := []any{now, id}
	if !isAdmin {
		if strings.TrimSpace(userID) == "" {
			return ErrNotFound
		}
		query += ` AND user_id = ?`
		args = append(args, userID)
	}

	res, err := s.writer.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("revoke api key: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("revoke api key rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	s.apiKeyTouchMu.Lock()
	delete(s.apiKeyLastTouch, id)
	s.apiKeyTouchMu.Unlock()
	return nil
}

// AuthenticateAPIKey verifies rawToken by SHA-256 hex digest, checks non-revoked and enabled user,
// and updates last_used_at.
func (s *Store) AuthenticateAPIKey(ctx context.Context, rawToken string) (APIKeyRecord, User, error) {
	rawToken = strings.TrimSpace(rawToken)
	if rawToken == "" {
		return APIKeyRecord{}, User{}, ErrNotFound
	}
	keyHash := hashAPIKey(rawToken)

	var (
		rec        APIKeyRecord
		scopesJSON string
		lastUsedAt sql.NullString
		createdAt  string
		revokedAt  sql.NullString

		u             User
		disabled      int
		userCreatedAt string
		userUpdatedAt string
	)
	err := s.reader.QueryRowContext(ctx,
		`SELECT k.id, k.user_id, k.name, k.prefix, k.key_hash, k.scopes_json, k.last_used_at, k.created_at, k.revoked_at,
		        u.id, u.username, u.display_name, u.password_hash, u.role, u.disabled, u.created_at, u.updated_at
		 FROM api_keys k
		 JOIN users u ON u.id = k.user_id
		 WHERE k.key_hash = ? AND k.revoked_at IS NULL AND u.disabled = 0`,
		keyHash,
	).Scan(
		&rec.ID, &rec.UserID, &rec.Name, &rec.Prefix, &rec.KeyHash, &scopesJSON, &lastUsedAt, &createdAt, &revokedAt,
		&u.ID, &u.Username, &u.DisplayName, &u.PasswordHash, &u.Role, &disabled, &userCreatedAt, &userUpdatedAt,
	)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return APIKeyRecord{}, User{}, ErrNotFound
		}
		return APIKeyRecord{}, User{}, fmt.Errorf("authenticate api key: %w", err)
	}
	if rec.Scopes, err = unmarshalStringSlice(scopesJSON); err != nil {
		return APIKeyRecord{}, User{}, fmt.Errorf("unmarshal api key scopes: %w", err)
	}
	if rec.LastUsedAt, err = parseNullTime(lastUsedAt); err != nil {
		return APIKeyRecord{}, User{}, err
	}
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return APIKeyRecord{}, User{}, err
	}
	if rec.RevokedAt, err = parseNullTime(revokedAt); err != nil {
		return APIKeyRecord{}, User{}, err
	}
	u.Disabled = disabled != 0
	if u.CreatedAt, err = parseTime(userCreatedAt); err != nil {
		return APIKeyRecord{}, User{}, err
	}
	if u.UpdatedAt, err = parseTime(userUpdatedAt); err != nil {
		return APIKeyRecord{}, User{}, err
	}

	now := time.Now().UTC()
	shouldTouch := rec.LastUsedAt == nil || now.Sub(*rec.LastUsedAt) >= time.Minute
	s.apiKeyTouchMu.Lock()
	if s.apiKeyLastTouch == nil {
		s.apiKeyLastTouch = make(map[string]time.Time)
	}
	if last, ok := s.apiKeyLastTouch[rec.ID]; ok && now.Sub(last) < time.Minute {
		shouldTouch = false
	}
	if shouldTouch {
		s.apiKeyLastTouch[rec.ID] = now
	}
	s.apiKeyTouchMu.Unlock()
	if shouldTouch {
		if _, err := s.writer.ExecContext(ctx,
			`UPDATE api_keys SET last_used_at = ? WHERE id = ?`,
			formatTime(now), rec.ID,
		); err != nil {
			s.apiKeyTouchMu.Lock()
			delete(s.apiKeyLastTouch, rec.ID)
			s.apiKeyTouchMu.Unlock()
			return APIKeyRecord{}, User{}, fmt.Errorf("update api key last_used_at: %w", err)
		}
		rec.LastUsedAt = &now
	}
	return rec, u, nil
}
