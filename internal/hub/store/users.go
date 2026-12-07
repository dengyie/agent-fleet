package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
)

type User struct {
	ID           string    `json:"id"`
	Username     string    `json:"username"`
	PasswordHash string    `json:"-"`
	Role         string    `json:"role"`
	Disabled     bool      `json:"disabled"`
	CreatedAt    time.Time `json:"created_at"`
	UpdatedAt    time.Time `json:"updated_at"`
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
		`INSERT INTO users (id, username, password_hash, role, disabled, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?)`,
		u.ID, u.Username, u.PasswordHash, u.Role, disabled, formatTime(u.CreatedAt), formatTime(u.UpdatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return User{}, fmt.Errorf("%w: username %q already exists", ErrConflict, u.Username)
		}
		return User{}, fmt.Errorf("create user: %w", err)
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
	if err := row.Scan(&u.ID, &u.Username, &u.PasswordHash, &u.Role, &disabled, &createdAt, &updatedAt); err != nil {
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
		`SELECT id, username, password_hash, role, disabled, created_at, updated_at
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
		`SELECT id, username, password_hash, role, disabled, created_at, updated_at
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
		`SELECT id, username, password_hash, role, disabled, created_at, updated_at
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
