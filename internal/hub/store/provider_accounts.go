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

type ProviderAccountRecord struct {
	ID             string          `json:"id"`
	Provider       string          `json:"provider"`
	Label          string          `json:"label"`
	Slot           int             `json:"slot"`
	CredentialsEnc []byte          `json:"-"`
	MetadataJSON   json.RawMessage `json:"metadata,omitempty"`
	Status         string          `json:"status"`
	CreatedAt      time.Time       `json:"created_at"`
	UpdatedAt      time.Time       `json:"updated_at"`
}

// UpsertProviderAccount inserts or updates a provider account keyed by ID (or by (provider, slot) when ID is empty).
func (s *Store) UpsertProviderAccount(ctx context.Context, rec ProviderAccountRecord) (ProviderAccountRecord, error) {
	if strings.TrimSpace(rec.Provider) == "" {
		return ProviderAccountRecord{}, errors.New("provider must not be empty")
	}
	now := time.Now().UTC()
	if rec.Status == "" {
		rec.Status = "active"
	}
	if rec.CreatedAt.IsZero() {
		rec.CreatedAt = now
	}
	if rec.UpdatedAt.IsZero() {
		rec.UpdatedAt = now
	}
	creds := rec.CredentialsEnc
	if creds == nil {
		creds = []byte{}
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return ProviderAccountRecord{}, fmt.Errorf("begin upsert provider account: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if rec.ID == "" {
		var existingID, existingCreated string
		lookupErr := tx.QueryRowContext(ctx,
			`SELECT id, created_at FROM provider_accounts WHERE provider = ? AND slot = ?`,
			rec.Provider, rec.Slot,
		).Scan(&existingID, &existingCreated)
		if lookupErr == nil {
			rec.ID = existingID
			if parsed, parseErr := parseTime(existingCreated); parseErr == nil {
				rec.CreatedAt = parsed
			}
		} else if !errors.Is(lookupErr, sql.ErrNoRows) {
			return ProviderAccountRecord{}, fmt.Errorf("lookup provider account by slot: %w", lookupErr)
		} else {
			rec.ID = uuid.NewString()
		}
	}

	_, err = tx.ExecContext(ctx,
		`INSERT INTO provider_accounts (
		     id, provider, label, slot, credentials_enc, metadata_json, status, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		     provider = excluded.provider,
		     label = excluded.label,
		     slot = excluded.slot,
		     credentials_enc = excluded.credentials_enc,
		     metadata_json = excluded.metadata_json,
		     status = excluded.status,
		     updated_at = excluded.updated_at`,
		rec.ID, rec.Provider, rec.Label, rec.Slot, creds, normalizeJSON(rec.MetadataJSON),
		rec.Status, formatTime(rec.CreatedAt), formatTime(rec.UpdatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return ProviderAccountRecord{}, fmt.Errorf("%w: provider %q slot %d already exists", ErrConflict, rec.Provider, rec.Slot)
		}
		return ProviderAccountRecord{}, fmt.Errorf("upsert provider account: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return ProviderAccountRecord{}, fmt.Errorf("commit upsert provider account: %w", err)
	}
	return rec, nil
}

func scanProviderAccount(row interface{ Scan(...any) error }) (ProviderAccountRecord, error) {
	var (
		rec       ProviderAccountRecord
		metaJSON  string
		createdAt string
		updatedAt string
	)
	if err := row.Scan(
		&rec.ID, &rec.Provider, &rec.Label, &rec.Slot, &rec.CredentialsEnc,
		&metaJSON, &rec.Status, &createdAt, &updatedAt,
	); err != nil {
		return ProviderAccountRecord{}, err
	}
	if metaJSON != "" {
		rec.MetadataJSON = json.RawMessage(metaJSON)
	}
	var err error
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return ProviderAccountRecord{}, err
	}
	if rec.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return ProviderAccountRecord{}, err
	}
	return rec, nil
}

// ListProviderAccounts lists provider accounts optionally filtered by provider.
func (s *Store) ListProviderAccounts(ctx context.Context, provider string) ([]ProviderAccountRecord, error) {
	query := `SELECT id, provider, label, slot, credentials_enc, metadata_json, status, created_at, updated_at
	          FROM provider_accounts`
	var args []any
	if provider != "" {
		query += " WHERE provider = ?"
		args = append(args, provider)
	}
	query += " ORDER BY provider ASC, slot ASC, created_at ASC"

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list provider accounts: %w", err)
	}
	defer rows.Close()

	var out []ProviderAccountRecord
	for rows.Next() {
		rec, err := scanProviderAccount(rows)
		if err != nil {
			return nil, fmt.Errorf("scan provider account: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate provider accounts: %w", err)
	}
	return out, nil
}

// GetProviderAccount fetches a provider account by ID.
func (s *Store) GetProviderAccount(ctx context.Context, id string) (ProviderAccountRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, provider, label, slot, credentials_enc, metadata_json, status, created_at, updated_at
		 FROM provider_accounts WHERE id = ?`, id,
	)
	rec, err := scanProviderAccount(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ProviderAccountRecord{}, ErrNotFound
		}
		return ProviderAccountRecord{}, fmt.Errorf("get provider account: %w", err)
	}
	return rec, nil
}

// DeleteProviderAccount deletes a provider account by ID.
func (s *Store) DeleteProviderAccount(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM provider_accounts WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete provider account: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete provider account rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}
