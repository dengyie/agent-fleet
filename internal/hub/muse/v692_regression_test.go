package muse

import (
	"fmt"
	"sync"
	"testing"
)

func TestMuseInFlightLockNotEvictedWhileActive(t *testing.T) {
	svc := NewService(nil, nil, nil)

	releaseActive := svc.acquireInFlightLock("hot-key")
	// Pump more than maxIdempotencyCache distinct entries concurrently with active lock.
	for i := 0; i < maxIdempotencyCache+50; i++ {
		rel := svc.acquireInFlightLock(fmt.Sprintf("other-%d", i))
		rel()
	}

	// Second acquirer on hot-key must block until releaseActive runs.
	acquired := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		rel2 := svc.acquireInFlightLock("hot-key")
		close(acquired)
		rel2()
	}()

	select {
	case <-acquired:
		t.Fatal("active in-flight lock was evicted and bypassed")
	default:
	}

	releaseActive()
	wg.Wait()

	svc.msgMu.Lock()
	remaining := len(svc.msgInFly)
	svc.msgMu.Unlock()
	if remaining != 0 {
		t.Fatalf("expected all released in-flight lock entries cleaned up, got %d", remaining)
	}
}

func TestMuseApprovalRevisionBoundedEvictionPreservesRecent(t *testing.T) {
	svc := NewService(nil, nil, nil)
	for i := 0; i < maxIdempotencyCache+20; i++ {
		svc.rememberApprovalRevision("acc-1", fmt.Sprintf("ap-%d", i), int64(i+1))
	}
	latestKey := fmt.Sprintf("ap-%d", maxIdempotencyCache+19)
	if got := svc.getApprovalRevision("acc-1", latestKey); got != int64(maxIdempotencyCache+20) {
		t.Fatalf("latest approval revision lost after eviction: got %d", got)
	}
	if got := svc.getApprovalRevision("acc-1", "ap-0"); got != 0 {
		t.Fatalf("expected oldest approval revision evicted, got %d", got)
	}
}
