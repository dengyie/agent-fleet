package artifacts

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"sync"
	"testing"
	"time"
)

func TestConcurrentPutAndRunGC(t *testing.T) {
	as, _, _ := openTestArtifactStore(t, 4096)
	ctx := context.Background()

	type saved struct {
		id      string
		payload []byte
	}

	var (
		mu     sync.Mutex
		active []saved
		wg     sync.WaitGroup
		errCh  = make(chan error, 64)
	)

	// Writers storing a mix of short-lived (expired quickly) and long-lived blobs.
	for w := 0; w < 4; w++ {
		wg.Add(1)
		go func(worker int) {
			defer wg.Done()
			for i := 0; i < 8; i++ {
				payload := []byte(fmt.Sprintf("worker-%d-item-%d-artifact-payload", worker, i))
				ttl := time.Hour
				isActive := true
				if i%3 == 0 {
					ttl = 1 * time.Millisecond
					isActive = false
				}
				rec, err := as.Put(ctx, fmt.Sprintf("f-%d-%d.txt", worker, i), "text/plain", "", "", bytes.NewReader(payload), ttl)
				if err != nil {
					errCh <- fmt.Errorf("Put(%d,%d): %w", worker, i, err)
					return
				}
				if isActive {
					mu.Lock()
					active = append(active, saved{id: rec.ID, payload: payload})
					mu.Unlock()
				}
				time.Sleep(2 * time.Millisecond)
			}
		}(w)
	}

	// Concurrent GC runners.
	for g := 0; g < 2; g++ {
		wg.Add(1)
		go func(gcID int) {
			defer wg.Done()
			for i := 0; i < 10; i++ {
				if _, err := as.RunGC(ctx, time.Now().UTC()); err != nil {
					errCh <- fmt.Errorf("RunGC(%d,%d): %w", gcID, i, err)
					return
				}
				time.Sleep(2 * time.Millisecond)
			}
		}(g)
	}

	wg.Wait()
	close(errCh)
	for err := range errCh {
		t.Fatal(err)
	}

	// Run one final GC and verify every active artifact still opens with exact bytes.
	if _, err := as.RunGC(ctx, time.Now().UTC()); err != nil {
		t.Fatalf("final RunGC: %v", err)
	}
	for _, item := range active {
		_, rc, err := as.Open(ctx, item.id)
		if err != nil {
			t.Fatalf("active artifact %s failed to open after concurrent Put/RunGC: %v", item.id, err)
		}
		got, err := io.ReadAll(rc)
		_ = rc.Close()
		if err != nil {
			t.Fatalf("read active artifact %s: %v", item.id, err)
		}
		if !bytes.Equal(got, item.payload) {
			t.Fatalf("active artifact %s content mismatch: got %q want %q", item.id, got, item.payload)
		}
	}
}
