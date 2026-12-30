package artifacts

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const (
	DefaultMaxBytes     = int64(64 * 1024 * 1024)
	MaxAllowedBytes     = int64(256 * 1024 * 1024)
	DefaultPreviewBytes = 64 * 1024
)

var (
	ErrTooLarge    = errors.New("artifact exceeds maximum allowed size")
	ErrInvalidPath = errors.New("invalid artifact storage path")
)

// Store implements a content-addressed artifact blob store backed by disk storage and *store.Store.
type Store struct {
	artifactsDir string
	db           *store.Store
	maxBytes     int64
	gcMu         sync.RWMutex
}

// NewStore creates a content-addressed artifact Store.
// maxBytes defaults to 64 MiB when <= 0 and is hard-capped at 256 MiB.
func NewStore(artifactsDir string, db *store.Store, maxBytes int64) *Store {
	if maxBytes <= 0 {
		maxBytes = DefaultMaxBytes
	}
	if maxBytes > MaxAllowedBytes {
		maxBytes = MaxAllowedBytes
	}
	return &Store{
		artifactsDir: artifactsDir,
		db:           db,
		maxBytes:     maxBytes,
	}
}

// Put streams r to a temporary file while hashing SHA256 and enforcing maxBytes,
// atomically places the blob at <artifactsDir>/<sha256[:2]>/<sha256>, and records metadata in SQLite.
func (s *Store) Put(ctx context.Context, name, mimeType, jobID, sessionID string, r io.Reader, ttl time.Duration) (store.ArtifactRecord, error) {
	if s == nil || s.db == nil {
		return store.ArtifactRecord{}, errors.New("artifact store db is nil")
	}
	if strings.TrimSpace(s.artifactsDir) == "" {
		return store.ArtifactRecord{}, errors.New("artifactsDir must not be empty")
	}
	if r == nil {
		return store.ArtifactRecord{}, errors.New("reader must not be nil")
	}
	cleanName := strings.TrimSpace(name)
	if cleanName == "" {
		return store.ArtifactRecord{}, errors.New("artifact name must not be empty")
	}
	if strings.TrimSpace(mimeType) == "" {
		mimeType = "application/octet-stream"
	}

	if err := os.MkdirAll(s.artifactsDir, 0o750); err != nil {
		return store.ArtifactRecord{}, fmt.Errorf("create artifacts dir: %w", err)
	}

	tmpFile, err := os.CreateTemp(s.artifactsDir, ".upload-*.tmp")
	if err != nil {
		return store.ArtifactRecord{}, fmt.Errorf("create temp artifact file: %w", err)
	}
	tmpPath := tmpFile.Name()
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.Remove(tmpPath)
		}
	}()

	hasher := sha256.New()
	written, err := io.Copy(io.MultiWriter(tmpFile, hasher), io.LimitReader(r, s.maxBytes+1))
	if err != nil {
		_ = tmpFile.Close()
		return store.ArtifactRecord{}, fmt.Errorf("stream artifact: %w", err)
	}
	if written > s.maxBytes {
		_ = tmpFile.Close()
		return store.ArtifactRecord{}, fmt.Errorf("%w: limit is %d bytes", ErrTooLarge, s.maxBytes)
	}
	if err := tmpFile.Sync(); err != nil {
		_ = tmpFile.Close()
		return store.ArtifactRecord{}, fmt.Errorf("sync temp artifact file: %w", err)
	}
	if err := tmpFile.Close(); err != nil {
		return store.ArtifactRecord{}, fmt.Errorf("close temp artifact file: %w", err)
	}

	sum := hex.EncodeToString(hasher.Sum(nil))
	relPath := sum[:2] + "/" + sum
	dstDir := filepath.Join(s.artifactsDir, sum[:2])
	dstPath := filepath.Join(dstDir, sum)

	// Hold read lock across prefix dir creation, blob placement, and DB row creation
	// so RunGC cannot remove an empty prefix dir or unreferenced blob before CreateArtifact commits.
	s.gcMu.RLock()
	defer s.gcMu.RUnlock()

	if err := os.MkdirAll(dstDir, 0o750); err != nil {
		return store.ArtifactRecord{}, fmt.Errorf("create blob prefix dir: %w", err)
	}

	if _, statErr := os.Stat(dstPath); statErr == nil {
		// Content-addressed blob already exists; remove redundant temp file.
		_ = os.Remove(tmpPath)
		cleanupTmp = false
	} else if os.IsNotExist(statErr) {
		if err := os.Rename(tmpPath, dstPath); err != nil {
			// Handle concurrent upload of identical content gracefully.
			if _, raceErr := os.Stat(dstPath); raceErr == nil {
				_ = os.Remove(tmpPath)
			} else {
				return store.ArtifactRecord{}, fmt.Errorf("move artifact blob into place: %w", err)
			}
		}
		cleanupTmp = false
	} else {
		return store.ArtifactRecord{}, fmt.Errorf("stat destination blob: %w", statErr)
	}

	now := time.Now().UTC()
	var expiresAt *time.Time
	if ttl > 0 {
		exp := now.Add(ttl)
		expiresAt = &exp
	}

	rec, err := s.db.CreateArtifact(ctx, store.ArtifactRecord{
		SessionID:   sessionID,
		JobID:       jobID,
		Name:        cleanName,
		MimeType:    mimeType,
		SizeBytes:   written,
		StoragePath: relPath,
		SHA256:      sum,
		CreatedAt:   now,
		ExpiresAt:   expiresAt,
	})
	if err != nil {
		return store.ArtifactRecord{}, err
	}
	return rec, nil
}

// Open fetches the artifact record and opens a read stream for its underlying blob.
func (s *Store) Open(ctx context.Context, id string) (store.ArtifactRecord, io.ReadCloser, error) {
	if s == nil || s.db == nil {
		return store.ArtifactRecord{}, nil, errors.New("artifact store db is nil")
	}
	rec, err := s.db.GetArtifact(ctx, id)
	if err != nil {
		return store.ArtifactRecord{}, nil, err
	}
	blobPath, err := s.resolveBlobPath(rec.StoragePath)
	if err != nil {
		return store.ArtifactRecord{}, nil, err
	}
	f, err := os.Open(blobPath)
	if err != nil {
		return store.ArtifactRecord{}, nil, fmt.Errorf("open artifact blob: %w", err)
	}
	return rec, f, nil
}

// Preview reads up to maxBytes (default 64 KiB) from the artifact and reports whether it was truncated.
func (s *Store) Preview(ctx context.Context, id string, maxBytes int) (store.ArtifactRecord, []byte, bool, error) {
	if maxBytes <= 0 {
		maxBytes = DefaultPreviewBytes
	}
	rec, rc, err := s.Open(ctx, id)
	if err != nil {
		return store.ArtifactRecord{}, nil, false, err
	}
	defer rc.Close()

	data, err := io.ReadAll(io.LimitReader(rc, int64(maxBytes)+1))
	if err != nil {
		return store.ArtifactRecord{}, nil, false, fmt.Errorf("read artifact preview: %w", err)
	}
	if len(data) > maxBytes {
		return rec, data[:maxBytes], true, nil
	}
	return rec, data, false, nil
}

// RunGC deletes expired artifact rows and unlinks any SHA256 blobs that are no longer referenced.
func (s *Store) RunGC(ctx context.Context, now time.Time) (int, error) {
	if s == nil || s.db == nil {
		return 0, errors.New("artifact store db is nil")
	}
	if now.IsZero() {
		now = time.Now().UTC()
	}

	s.gcMu.Lock()
	defer s.gcMu.Unlock()

	hashes, err := s.db.DeleteExpiredArtifacts(ctx, now)
	if err != nil {
		return 0, err
	}

	removed := 0
	for _, h := range hashes {
		if !isHexSHA256(h) {
			continue
		}
		blobPath, err := s.resolveBlobPath(h[:2] + "/" + h)
		if err != nil {
			return removed, err
		}
		if err := os.Remove(blobPath); err != nil {
			if os.IsNotExist(err) {
				continue
			}
			return removed, fmt.Errorf("remove expired blob %s: %w", h, err)
		}
		removed++
		_ = os.Remove(filepath.Dir(blobPath))
	}
	return removed, nil
}

func (s *Store) resolveBlobPath(storagePath string) (string, error) {
	if strings.TrimSpace(storagePath) == "" {
		return "", ErrInvalidPath
	}
	baseAbs, err := filepath.Abs(s.artifactsDir)
	if err != nil {
		return "", fmt.Errorf("resolve artifactsDir: %w", err)
	}
	candidate := filepath.Join(baseAbs, filepath.FromSlash(storagePath))
	candAbs, err := filepath.Abs(candidate)
	if err != nil {
		return "", fmt.Errorf("resolve blob path: %w", err)
	}
	rel, err := filepath.Rel(baseAbs, candAbs)
	if err != nil || rel == "." || strings.HasPrefix(rel, "..") || filepath.IsAbs(rel) {
		return "", ErrInvalidPath
	}
	return candAbs, nil
}

func isHexSHA256(s string) bool {
	if len(s) != 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F')) {
			return false
		}
	}
	return true
}
