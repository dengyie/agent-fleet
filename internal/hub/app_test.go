package hub

import (
	"context"
	"sync/atomic"
	"testing"
	"time"
)

func TestTurnEventRecoveryLoopStopsWhenContextIsCanceled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	var calls atomic.Int32
	done := make(chan struct{})

	go func() {
		defer close(done)
		runTurnEventRecoveryLoop(ctx, time.Millisecond, func(loopCtx context.Context) {
			if loopCtx.Err() != nil {
				t.Errorf("recovery callback received canceled context: %v", loopCtx.Err())
			}
			if calls.Add(1) == 2 {
				cancel()
			}
		})
	}()

	select {
	case <-done:
	case <-time.After(time.Second):
		cancel()
		t.Fatal("turn event recovery loop did not stop after context cancellation")
	}
	if got := calls.Load(); got != 2 {
		t.Fatalf("expected two periodic recovery calls before cancellation, got %d", got)
	}
}
