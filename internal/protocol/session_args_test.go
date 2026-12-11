package protocol

import (
	"encoding/json"
	"testing"
)

func TestSessionArgsPreserveExplicitZeroOnWire(t *testing.T) {
	for name, value := range map[string]any{
		"start": SessionStartArgs{Engine: EngineAGY, Prompt: "start", AccountSlotExplicit: true},
		"send":  SessionSendArgs{Engine: EngineAGY, Text: "send", AccountSlotExplicit: true, EnableBidirectionalControl: true},
	} {
		t.Run(name, func(t *testing.T) {
			raw, err := json.Marshal(value)
			if err != nil {
				t.Fatal(err)
			}
			var fields map[string]json.RawMessage
			if err := json.Unmarshal(raw, &fields); err != nil {
				t.Fatal(err)
			}
			if string(fields["account_slot"]) != "0" || string(fields["account_slot_explicit"]) != "true" {
				t.Fatalf("explicit default slot missing from wire: %s", raw)
			}
		})
	}
}

func TestSessionArgsDecodeSlotPresence(t *testing.T) {
	for _, tc := range []struct {
		name string
		slot string
		want bool
	}{
		{"omitted", "", false},
		{"null", `,"account_slot":null`, false},
		{"zero", `,"account_slot":0`, true},
		{"marker", `,"account_slot_explicit":true`, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			raw := []byte(`{"engine":"agy","session_id":"session","prompt":"start","text":"send","model":"model","effort":"high","mode":"auto","native_id":"native","enable_bidirectional_control":true` + tc.slot + `}`)
			var start SessionStartArgs
			if err := json.Unmarshal(raw, &start); err != nil || start.AccountSlotExplicit != tc.want || start.Prompt != "start" || start.Model != "model" || start.NativeID != "native" || !start.EnableBidirectionalControl {
				t.Fatalf("start presence lost: %+v err=%v", start, err)
			}
			var send SessionSendArgs
			if err := json.Unmarshal(raw, &send); err != nil || send.AccountSlotExplicit != tc.want || send.Text != "send" || send.Prompt != "start" || send.NativeID != "native" || !send.EnableBidirectionalControl {
				t.Fatalf("send fields lost: %+v err=%v", send, err)
			}
		})
	}
}
