package realtime

import (
	"context"
	"encoding/json"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestExplicitDefaultSlotRequiresCurrentConnectionCapability(t *testing.T) {
	hub := NewNodeHub()
	hub.Register("node", nil, nil)
	cmd := protocol.SignedCommand{Payload: protocol.CommandPayload{
		NodeID: "node", Action: "session.start",
		Args: json.RawMessage(`{"engine":"agy","account_slot":0,"account_slot_explicit":true,"prompt":"default profile"}`),
	}}
	err := hub.SendCommand(context.Background(), "node", cmd)
	if err == nil || !strings.Contains(err.Error(), "node protocol capability required") {
		t.Fatalf("explicit default slot reached a connection without Hello capability: %v", err)
	}
}

func TestExplicitDefaultSlotUsesCurrentConnectionAfterReplacement(t *testing.T) {
	hub := NewNodeHub()
	first := hub.Register("node", nil, nil)
	if !first.SetHelloCapabilities(map[string]protocol.CapabilityEvidence{
		protocol.CapabilitySessionAccountSlotPresence: {Status: protocol.CapSupported, Source: "test"},
	}) {
		t.Fatal("first Hello capability was not accepted")
	}
	second := hub.Register("node", nil, nil)
	if second == first {
		t.Fatal("replacement reused the old NodeConn")
	}
	cmd := protocol.SignedCommand{Payload: protocol.CommandPayload{
		NodeID: "node", Action: "session.start",
		Args: json.RawMessage(`{"engine":"agy","account_slot":0,"account_slot_explicit":true}`),
	}}
	if err := hub.SendCommand(context.Background(), "node", cmd); err != ErrProtocolCapabilityRequired {
		t.Fatalf("replacement inherited prior capability: %v", err)
	}
}

func TestReplayConnectionCannotSendThroughReplacement(t *testing.T) {
	hub := NewNodeHub()
	old := hub.Register("node", nil, nil)
	if !old.SetHelloCapabilities(map[string]protocol.CapabilityEvidence{
		protocol.CapabilitySessionAccountSlotPresence: {Status: protocol.CapSupported, Source: "test"},
	}) {
		t.Fatal("old Hello capability was not accepted")
	}
	hub.Register("node", nil, nil)
	cmd := protocol.SignedCommand{Payload: protocol.CommandPayload{
		NodeID: "node", Action: "session.start",
		Args: json.RawMessage(`{"engine":"agy","account_slot":0,"account_slot_explicit":true}`),
	}}
	if err := hub.SendCommandOnConnection(context.Background(), "node", old, cmd); err != ErrNodeConnectionReplaced {
		t.Fatalf("stale replay was allowed to target replacement connection: %v", err)
	}
}

func TestExplicitDefaultSlotPassesHelloGateBeforeSocketWrite(t *testing.T) {
	hub := NewNodeHub()
	nc := hub.Register("node", nil, nil)
	if !nc.SetHelloCapabilities(map[string]protocol.CapabilityEvidence{
		protocol.CapabilitySessionAccountSlotPresence: {Status: protocol.CapSupported, Source: "test"},
	}) {
		t.Fatal("Hello capability was not accepted")
	}
	cmd := protocol.SignedCommand{Payload: protocol.CommandPayload{
		NodeID: "node", Action: "session.start",
		Args: json.RawMessage(`{"engine":"agy","account_slot":0,"account_slot_explicit":true}`),
	}}
	if err := hub.SendCommand(context.Background(), "node", cmd); err != ErrNodeClosed {
		t.Fatalf("supported current connection should pass capability gate and fail at socket, got %v", err)
	}
}

func TestOrdinaryCommandsRemainUngatedBeforeHello(t *testing.T) {
	hub := NewNodeHub()
	hub.Register("node", nil, nil)
	cmd := protocol.SignedCommand{Payload: protocol.CommandPayload{
		NodeID: "node", Action: "session.stop",
		Args: json.RawMessage(`{"engine":"agy","account_slot":0,"account_slot_explicit":true}`),
	}}
	if err := hub.SendCommand(context.Background(), "node", cmd); err != ErrNodeClosed {
		t.Fatalf("ordinary command unexpectedly hit capability gate: %v", err)
	}
}
