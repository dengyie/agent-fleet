package artifacts

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func openTestArtifactStore(t *testing.T, maxBytes int64) (*Store, *store.Store, string) {
	t.Helper()
	db, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() {
		if err := db.Close(); err != nil {
			t.Errorf("db.Close: %v", err)
		}
	})
	artDir := filepath.Join(t.TempDir(), "artifacts")
	return NewStore(artDir, db, maxBytes), db, artDir
}

func TestNewStoreLimitsAndPutOpenPreview(t *testing.T) {
	s1 := NewStore("dir", nil, 0)
	if s1.maxBytes != DefaultMaxBytes {
		t.Fatalf("expected DefaultMaxBytes %d, got %d", DefaultMaxBytes, s1.maxBytes)
	}
	s2 := NewStore("dir", nil, 512*1024*1024)
	if s2.maxBytes != MaxAllowedBytes {
		t.Fatalf("expected MaxAllowedBytes %d, got %d", MaxAllowedBytes, s2.maxBytes)
	}

	as, db, artDir := openTestArtifactStore(t, 128)
	ctx := context.Background()

	job, _, err := db.CreateJobWithSteps(ctx, store.JobRecord{Title: "Art Job"}, nil)
	if err != nil {
		t.Fatalf("CreateJobWithSteps: %v", err)
	}

	payload := bytes.Repeat([]byte("hello-artifact-"), 5) // 75 bytes
	rec, err := as.Put(ctx, "report.txt", "text/plain", job.ID, "", bytes.NewReader(payload), 0)
	if err != nil {
		t.Fatalf("Put: %v", err)
	}

	sum := sha256.Sum256(payload)
	wantHash := hex.EncodeToString(sum[:])
	if rec.SHA256 != wantHash || rec.SizeBytes != int64(len(payload)) {
		t.Fatalf("unexpected artifact record: %+v", rec)
	}
	blobPath := filepath.Join(artDir, wantHash[:2], wantHash)
	if _, err := os.Stat(blobPath); err != nil {
		t.Fatalf("expected blob at %s: %v", blobPath, err)
	}

	// Open full stream
	gotRec, rc, err := as.Open(ctx, rec.ID)
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	gotBytes, err := io.ReadAll(rc)
	_ = rc.Close()
	if err != nil || !bytes.Equal(gotBytes, payload) || gotRec.ID != rec.ID {
		t.Fatalf("Open content mismatch: len=%d err=%v", len(gotBytes), err)
	}

	// Preview without truncation
	_, prevFull, truncFull, err := as.Preview(ctx, rec.ID, 100)
	if err != nil || truncFull || !bytes.Equal(prevFull, payload) {
		t.Fatalf("Preview full mismatch: trunc=%v len=%d err=%v", truncFull, len(prevFull), err)
	}

	// Preview with truncation
	_, prevTrunc, truncFlag, err := as.Preview(ctx, rec.ID, 16)
	if err != nil || !truncFlag || !bytes.Equal(prevTrunc, payload[:16]) {
		t.Fatalf("Preview truncated mismatch: trunc=%v len=%d err=%v", truncFlag, len(prevTrunc), err)
	}

	// Exceed maxBytes -> ErrTooLarge and no leftover temp files
	oversize := bytes.Repeat([]byte("X"), 129)
	if _, err := as.Put(ctx, "too-big.bin", "", job.ID, "", bytes.NewReader(oversize), 0); !errors.Is(err, ErrTooLarge) {
		t.Fatalf("expected ErrTooLarge, got %v", err)
	}
	entries, err := os.ReadDir(artDir)
	if err != nil {
		t.Fatalf("ReadDir artDir: %v", err)
	}
	for _, ent := range entries {
		if !ent.IsDir() {
			t.Fatalf("unexpected leftover file in artifactsDir: %s", ent.Name())
		}
	}

	// Permanent artifact (ttl=0) is untouched by RunGC
	removed, err := as.RunGC(ctx, time.Now().UTC().Add(365*24*time.Hour))
	if err != nil || removed != 0 {
		t.Fatalf("expected 0 removed for ttl=0 artifact, got %d (%v)", removed, err)
	}
}

func TestDeduplicationAndRefCountedGC(t *testing.T) {
	as, _, artDir := openTestArtifactStore(t, 1024*1024)
	ctx := context.Background()

	content := []byte("identical-content-across-two-artifacts")
	sum := sha256.Sum256(content)
	hashHex := hex.EncodeToString(sum[:])
	blobPath := filepath.Join(artDir, hashHex[:2], hashHex)

	// Upload two artifact rows with identical content but different TTLs.
	r1, err := as.Put(ctx, "first.log", "text/plain", "", "", bytes.NewReader(content), time.Hour)
	if err != nil {
		t.Fatalf("Put r1: %v", err)
	}
	r2, err := as.Put(ctx, "second.log", "text/plain", "", "", bytes.NewReader(content), 24*time.Hour)
	if err != nil {
		t.Fatalf("Put r2: %v", err)
	}
	if r1.SHA256 != r2.SHA256 || r1.ID == r2.ID {
		t.Fatalf("expected distinct artifact rows sharing SHA256: r1=%+v r2=%+v", r1, r2)
	}

	// GC after 2 hours: r1 expires, r2 remains -> blob file MUST survive!
	t1 := r1.CreatedAt.Add(2 * time.Hour)
	removed1, err := as.RunGC(ctx, t1)
	if err != nil {
		t.Fatalf("RunGC pass 1: %v", err)
	}
	if removed1 != 0 {
		t.Fatalf("expected 0 blobs unlinked while r2 still references %s, got %d", hashHex, removed1)
	}
	if _, err := os.Stat(blobPath); err != nil {
		t.Fatalf("expected shared blob %s to still exist after r1 expired: %v", blobPath, err)
	}

	// Verify r2 is still readable
	_, rc, err := as.Open(ctx, r2.ID)
	if err != nil {
		t.Fatalf("Open r2 after r1 GC: %v", err)
	}
	got, err := io.ReadAll(rc)
	_ = rc.Close()
	if err != nil || !bytes.Equal(got, content) {
		t.Fatalf("r2 content mismatch after r1 GC: %q (%v)", string(got), err)
	}

	// GC after 25 hours: r2 expires too -> blob file MUST be unlinked!
	t2 := r2.CreatedAt.Add(25 * time.Hour)
	removed2, err := as.RunGC(ctx, t2)
	if err != nil {
		t.Fatalf("RunGC pass 2: %v", err)
	}
	if removed2 != 1 {
		t.Fatalf("expected 1 blob unlinked after all references expired, got %d", removed2)
	}
	if _, err := os.Stat(blobPath); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("expected shared blob %s to be deleted, stat err=%v", blobPath, err)
	}
	if _, _, err := as.Open(ctx, r2.ID); !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("expected store.ErrNotFound for expired r2, got %v", err)
	}
}
