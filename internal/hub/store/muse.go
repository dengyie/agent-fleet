package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
)

// MuseAccountRecord represents a Muse bot/channel account stored in muse_accounts.
type MuseAccountRecord struct {
	ID             string          `json:"id"`
	Name           string          `json:"name"`
	Provider       string          `json:"provider"`
	CredentialsEnc []byte          `json:"-"`
	ConfigJSON     json.RawMessage `json:"config,omitempty"`
	Status         string          `json:"status"`
	CreatedAt      time.Time       `json:"created_at"`
	UpdatedAt      time.Time       `json:"updated_at"`
}

// UpsertMuseAccount inserts or updates a Muse account keyed by ID (or by name when ID is empty).
func (s *Store) UpsertMuseAccount(ctx context.Context, rec MuseAccountRecord) (MuseAccountRecord, error) {
	if strings.TrimSpace(rec.Name) == "" {
		return MuseAccountRecord{}, errors.New("muse account name must not be empty")
	}
	if strings.TrimSpace(rec.Provider) == "" {
		return MuseAccountRecord{}, errors.New("muse account provider must not be empty")
	}

	now := time.Now().UTC()
	if rec.Status == "" {
		rec.Status = "active"
	}
	if rec.CreatedAt.IsZero() {
		rec.CreatedAt = now
	} else {
		rec.CreatedAt = rec.CreatedAt.UTC()
	}
	if rec.UpdatedAt.IsZero() {
		rec.UpdatedAt = now
	} else {
		rec.UpdatedAt = rec.UpdatedAt.UTC()
	}
	creds := rec.CredentialsEnc
	if creds == nil {
		creds = []byte{}
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return MuseAccountRecord{}, fmt.Errorf("begin upsert muse account: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if rec.ID == "" {
		var existingID, existingCreated string
		lookupErr := tx.QueryRowContext(ctx,
			`SELECT id, created_at FROM muse_accounts WHERE name = ?`,
			rec.Name,
		).Scan(&existingID, &existingCreated)
		if lookupErr == nil {
			rec.ID = existingID
			if parsed, parseErr := parseTime(existingCreated); parseErr == nil {
				rec.CreatedAt = parsed
			}
		} else if !errors.Is(lookupErr, sql.ErrNoRows) {
			return MuseAccountRecord{}, fmt.Errorf("lookup muse account by name: %w", lookupErr)
		} else {
			rec.ID = uuid.NewString()
		}
	}

	var persistedCreated string
	err = tx.QueryRowContext(ctx,
		`INSERT INTO muse_accounts (
		     id, name, provider, credentials_enc, config_json, status, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		     name = excluded.name,
		     provider = excluded.provider,
		     credentials_enc = excluded.credentials_enc,
		     config_json = excluded.config_json,
		     status = excluded.status,
		     updated_at = excluded.updated_at
		 RETURNING created_at`,
		rec.ID, rec.Name, rec.Provider, creds, normalizeJSON(rec.ConfigJSON),
		rec.Status, formatTime(rec.CreatedAt), formatTime(rec.UpdatedAt),
	).Scan(&persistedCreated)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return MuseAccountRecord{}, fmt.Errorf("%w: muse account name %q already exists", ErrConflict, rec.Name)
		}
		return MuseAccountRecord{}, fmt.Errorf("upsert muse account: %w", err)
	}
	if rec.CreatedAt, err = parseTime(persistedCreated); err != nil {
		return MuseAccountRecord{}, err
	}
	if len(rec.ConfigJSON) == 0 {
		rec.ConfigJSON = json.RawMessage("{}")
	}

	if err := tx.Commit(); err != nil {
		return MuseAccountRecord{}, fmt.Errorf("commit upsert muse account: %w", err)
	}
	return rec, nil
}

// ListMuseAccounts returns all Muse accounts ordered by created_at ascending.
func (s *Store) ListMuseAccounts(ctx context.Context) ([]MuseAccountRecord, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, name, provider, credentials_enc, config_json, status, created_at, updated_at
		 FROM muse_accounts
		 ORDER BY created_at ASC, name ASC`,
	)
	if err != nil {
		return nil, fmt.Errorf("list muse accounts: %w", err)
	}
	defer rows.Close()

	out := []MuseAccountRecord{}
	for rows.Next() {
		rec, err := scanMuseAccount(rows)
		if err != nil {
			return nil, fmt.Errorf("scan muse account: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate muse accounts: %w", err)
	}
	return out, nil
}

// GetMuseAccount fetches a Muse account by ID.
func (s *Store) GetMuseAccount(ctx context.Context, id string) (MuseAccountRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, name, provider, credentials_enc, config_json, status, created_at, updated_at
		 FROM muse_accounts WHERE id = ?`, id,
	)
	rec, err := scanMuseAccount(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return MuseAccountRecord{}, ErrNotFound
		}
		return MuseAccountRecord{}, fmt.Errorf("get muse account: %w", err)
	}
	return rec, nil
}

// UpdateMuseAccountConfig updates config_json and/or status for a Muse account.
func (s *Store) UpdateMuseAccountConfig(ctx context.Context, id string, configJSON json.RawMessage, status string) error {
	cfgStr := string(configJSON)
	res, err := s.writer.ExecContext(ctx,
		`UPDATE muse_accounts
		 SET config_json = CASE WHEN ? != '' THEN ? ELSE config_json END,
		     status = CASE WHEN ? != '' THEN ? ELSE status END,
		     updated_at = ?
		 WHERE id = ?`,
		cfgStr, cfgStr, status, status, formatTime(time.Now().UTC()), id,
	)
	if err != nil {
		return fmt.Errorf("update muse account config: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update muse account config rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// DeleteMuseAccount deletes a Muse account by ID.
func (s *Store) DeleteMuseAccount(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM muse_accounts WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete muse account: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete muse account rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

func scanMuseAccount(row interface{ Scan(...any) error }) (MuseAccountRecord, error) {
	var (
		rec        MuseAccountRecord
		configJSON string
		createdAt  string
		updatedAt  string
	)
	if err := row.Scan(
		&rec.ID, &rec.Name, &rec.Provider, &rec.CredentialsEnc,
		&configJSON, &rec.Status, &createdAt, &updatedAt,
	); err != nil {
		return MuseAccountRecord{}, err
	}
	if configJSON != "" {
		rec.ConfigJSON = json.RawMessage(configJSON)
	}
	var err error
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return MuseAccountRecord{}, err
	}
	if rec.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return MuseAccountRecord{}, err
	}
	return rec, nil
}
