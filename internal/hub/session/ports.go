package session

import (
	"context"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// CommandDispatcher hands one already-committed session command to its owning
// node. It does not create commands or decide whether a browser request is new.
type CommandDispatcher interface {
	DispatchSessionCommand(context.Context, store.CommandRecord) (dispatched bool, err error)
}

// HistoryReader reads one bounded page from the exact native session on its
// owning node. It never returns credentials, local paths, or raw process data.
type HistoryReader interface {
	ReadSessionHistory(context.Context, store.SessionRecord, HistoryQuery) (HistoryResult, error)
}

// Publisher is deliberately narrow and typed so internal store records cannot
// accidentally be serialized directly to browser subscribers.
type Publisher interface {
	PublishSessionUpdated(store.SessionRecord)
	PublishSessionEvent(protocol.TranscriptEvent)
	PublishQueueUpdated(string, store.PromptQueueItem)
}

// EventProjector applies the public transcript allowlist before cache writes.
// The HTTP package owns the projection rules because it owns public DTO policy.
type EventProjector interface {
	ProjectTranscriptEvent(store.SessionRecord, protocol.TranscriptEvent) (protocol.TranscriptEvent, bool)
}
