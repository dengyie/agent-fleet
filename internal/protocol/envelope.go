package protocol

import (
	"encoding/json"
	"fmt"
	"time"
)

type FrameType string

const CapabilitySessionAccountSlotPresence = "session_account_slot_presence"

const (
	FrameHello           FrameType = "hello"
	FrameHeartbeat       FrameType = "heartbeat"
	FrameCommand         FrameType = "command"
	FrameCommandAck      FrameType = "command_ack"
	FrameCommandResult   FrameType = "command_result"
	FrameStreamEvent     FrameType = "stream_event"
	FrameRPCRequest      FrameType = "rpc_request"
	FrameRPCResponse     FrameType = "rpc_response"
	FramePing            FrameType = "ping"
	FramePong            FrameType = "pong"
	FrameSessionSync     FrameType = "session_sync"
	FrameTurnResult      FrameType = "turn_result"
	FrameApprovalRequest FrameType = "approval_request"
	FrameQuestionRequest FrameType = "question_request"
	FrameAGYLoginEvent   FrameType = "agy.login.event"
	FrameWorkflowStepLog FrameType = "workflow.step_log"
	FrameTerminalOutput  FrameType = "terminal.output"
	FrameTerminalExit    FrameType = "terminal.exit"
)

type Frame struct {
	Type    FrameType       `json:"type"`
	ID      string          `json:"id,omitempty"`
	TS      time.Time       `json:"ts"`
	Payload json.RawMessage `json:"payload,omitempty"`
}

type HelloPayload struct {
	NodeID               string                        `json:"node_id"`
	NodeName             string                        `json:"node_name"`
	Telemetry            NodeTelemetry                 `json:"telemetry"`
	ProtocolCapabilities map[string]CapabilityEvidence `json:"protocol_capabilities,omitempty"`
	ActiveTerminals      []TerminalOpenResponse        `json:"active_terminals,omitempty"`
}

type RPCRequest struct {
	Method string          `json:"method"`
	Params json.RawMessage `json:"params,omitempty"`
}

type RPCResponse struct {
	OK     bool            `json:"ok"`
	Result json.RawMessage `json:"result,omitempty"`
	Error  string          `json:"error,omitempty"`
}

func NewFrame(frameType FrameType, id string, payload any) (Frame, error) {
	var raw json.RawMessage
	if payload != nil {
		b, err := json.Marshal(payload)
		if err != nil {
			return Frame{}, fmt.Errorf("marshal frame payload: %w", err)
		}
		raw = b
	}
	return Frame{
		Type:    frameType,
		ID:      id,
		TS:      time.Now().UTC(),
		Payload: raw,
	}, nil
}

func EncodeFrame(f Frame) ([]byte, error) {
	if f.TS.IsZero() {
		f.TS = time.Now().UTC()
	}
	return json.Marshal(f)
}

func DecodeFrame(data []byte) (Frame, error) {
	var f Frame
	if err := json.Unmarshal(data, &f); err != nil {
		return Frame{}, fmt.Errorf("decode frame: %w", err)
	}
	if f.Type == "" {
		return Frame{}, fmt.Errorf("missing frame type")
	}
	return f, nil
}

func DecodePayload[T any](f Frame) (T, error) {
	var out T
	if len(f.Payload) == 0 {
		return out, fmt.Errorf("empty frame payload")
	}
	if err := json.Unmarshal(f.Payload, &out); err != nil {
		return out, fmt.Errorf("decode %s payload: %w", f.Type, err)
	}
	return out, nil
}
