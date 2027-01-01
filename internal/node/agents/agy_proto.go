package agents

import (
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

type protoKey struct {
	number uint64
	wire   uint8
}

type protoValue struct {
	varint uint64
	bytes  []byte
}

func parseProtoVarint(data []byte, pos int) (uint64, int, error) {
	var val uint64
	for shift := uint(0); shift < 70; shift += 7 {
		if pos >= len(data) {
			return 0, 0, errors.New("agy_proto_invalid")
		}
		b := data[pos]
		pos++
		if shift == 63 && b > 1 {
			return 0, 0, errors.New("agy_proto_invalid")
		}
		val |= uint64(b&0x7f) << shift
		if b < 0x80 {
			return val, pos, nil
		}
	}
	return 0, 0, errors.New("agy_proto_invalid")
}

func parseProtoFields(data []byte) (map[protoKey][]protoValue, error) {
	if len(data) > agyMaxBlobBytes {
		return nil, errors.New("agy_blob_invalid")
	}
	res := make(map[protoKey][]protoValue)
	pos := 0
	count := 0
	for pos < len(data) {
		tag, nextPos, err := parseProtoVarint(data, pos)
		if err != nil {
			return nil, err
		}
		pos = nextPos
		number := tag >> 3
		wire := uint8(tag & 7)
		count++
		if number < 1 || number >= (1<<29) || count > agyMaxProtoField {
			return nil, errors.New("agy_proto_invalid")
		}

		var pv protoValue
		switch wire {
		case 0:
			v, np, verr := parseProtoVarint(data, pos)
			if verr != nil {
				return nil, verr
			}
			pv.varint = v
			pos = np
		case 1:
			if 8 > len(data)-pos {
				return nil, errors.New("agy_proto_invalid")
			}
			pv.bytes = data[pos : pos+8]
			pos += 8
		case 2:
			size, np, serr := parseProtoVarint(data, pos)
			if serr != nil {
				return nil, serr
			}
			pos = np
			if size > uint64(len(data)-pos) {
				return nil, errors.New("agy_proto_invalid")
			}
			pv.bytes = data[pos : pos+int(size)]
			pos += int(size)
		case 5:
			if 4 > len(data)-pos {
				return nil, errors.New("agy_proto_invalid")
			}
			pv.bytes = data[pos : pos+4]
			pos += 4
		default:
			return nil, errors.New("agy_proto_invalid")
		}

		k := protoKey{number: number, wire: wire}
		res[k] = append(res[k], pv)
	}
	return res, nil
}

func protoOneVarint(msg map[protoKey][]protoValue, number uint64) (uint64, error) {
	vals := msg[protoKey{number: number, wire: 0}]
	if len(vals) > 1 {
		return 0, errors.New("agy_proto_ambiguous")
	}
	if len(vals) == 0 {
		return 0, nil
	}
	return vals[0].varint, nil
}

func protoOneBytes(msg map[protoKey][]protoValue, number uint64) ([]byte, error) {
	vals := msg[protoKey{number: number, wire: 2}]
	if len(vals) > 1 {
		return nil, errors.New("agy_proto_ambiguous")
	}
	if len(vals) == 0 {
		return nil, nil
	}
	return vals[0].bytes, nil
}

func protoText(msg map[protoKey][]protoValue, number uint64) (string, error) {
	b, err := protoOneBytes(msg, number)
	if err != nil {
		return "", err
	}
	return string(b), nil
}

func protoSubmessage(msg map[protoKey][]protoValue, number uint64) (map[protoKey][]protoValue, error) {
	b, err := protoOneBytes(msg, number)
	if err != nil {
		return nil, err
	}
	return parseProtoFields(b)
}

func protoTimestamp(meta map[protoKey][]protoValue) (time.Time, error) {
	stamp, err := protoSubmessage(meta, 1)
	if err != nil {
		return time.Time{}, err
	}
	secs, err := protoOneVarint(stamp, 1)
	if err != nil {
		return time.Time{}, err
	}
	nanos, err := protoOneVarint(stamp, 2)
	if err != nil {
		return time.Time{}, err
	}
	if secs == 0 {
		return time.Time{}, nil
	}
	if nanos >= 1_000_000_000 {
		return time.Time{}, errors.New("agy_timestamp_invalid")
	}
	return time.Unix(int64(secs), int64(nanos)).UTC(), nil
}

func projectAGYStep(sessionID, token string, index int64, kind, status uint64, payload, metadata []byte) ([]protocol.TranscriptEvent, error) {
	step, err := parseProtoFields(payload)
	if err != nil {
		return nil, err
	}
	meta, err := parseProtoFields(metadata)
	if err != nil {
		return nil, err
	}

	stepKind, err := protoOneVarint(step, 1)
	if err != nil || stepKind != kind {
		return nil, errors.New("agy_step_invalid")
	}
	stepStatus, err := protoOneVarint(step, 4)
	if err != nil || stepStatus != status || !agyValidStatuses[status] {
		return nil, errors.New("agy_step_invalid")
	}

	emittedAt, err := protoTimestamp(meta)
	if err != nil {
		return nil, err
	}

	var events []protocol.TranscriptEvent

	if modelMsg, merr := protoSubmessage(meta, 24); merr == nil {
		model, _ := protoText(modelMsg, 8)
		if model == "" {
			model, _ = protoText(modelMsg, 20)
		}
		if model != "" {
			if len(model) > 160 {
				model = model[:160]
			}
			events = append(events, protocol.TranscriptEvent{
				Kind:    "status",
				Payload: mustJSON(map[string]any{"model": model}),
			})
		}
	}

	switch kind {
	case 14, 15:
		bodyField := uint64(20)
		if kind == 14 {
			bodyField = 19
		}
		body, berr := protoSubmessage(step, bodyField)
		if berr != nil {
			return nil, berr
		}
		var text string
		if kind == 14 {
			text, _ = protoText(body, 2)
			if text == "" {
				text, _ = protoText(body, 1)
			}
			if text == "" {
				var parts []string
				for _, item := range body[protoKey{number: 3, wire: 2}] {
					if sub, serr := parseProtoFields(item.bytes); serr == nil {
						if t, _ := protoText(sub, 1); t != "" {
							parts = append(parts, t)
						}
					}
				}
				text = strings.Join(parts, "\n")
			}
		} else {
			text, _ = protoText(body, 8)
			if text == "" {
				text, _ = protoText(body, 1)
			}
		}
		text = protocol.RedactText(text)
		msgKind := "assistant_message"
		if kind == 14 {
			msgKind = "user_message"
		}
		for block, start := 0, 0; start < len(text); block, start = block+1, start+4000 {
			end := start + 4000
			if end > len(text) {
				end = len(text)
			}
			events = append(events, protocol.TranscriptEvent{
				Kind: msgKind,
				Payload: mustJSON(map[string]any{
					"text":         text[start:end],
					"message_id":   deterministicEventID(token, fmt.Sprintf("%d", index), fmt.Sprintf("message:%d", block)),
					"content_mode": "snapshot",
					"is_complete":  agyTerminalStatuses[status],
				}),
			})
		}

	case 5, 7, 8, 9, 21, 33, 132:
		call, cerr := protoSubmessage(meta, 4)
		if cerr != nil {
			return nil, cerr
		}
		name, _ := protoText(call, 2)
		if name == "" {
			name = agyFallbackToolName(kind)
		}
		if len(name) > 128 {
			name = name[:128]
		}
		rawArgs, _ := protoText(call, 3)
		callID := deterministicEventID(token, fmt.Sprintf("%d", index), "tool")
		callStatus := "running"
		if agyTerminalStatuses[status] {
			callStatus = "completed"
		}
		events = append(events, protocol.TranscriptEvent{
			Kind: "tool_call",
			Payload: mustJSON(map[string]any{
				"call_id":   callID,
				"tool_name": name,
				"arguments": protocol.RedactText(rawArgs),
				"status":    callStatus,
			}),
		})
		if agyTerminalStatuses[status] {
			resText, rerr := extractAGYToolResult(kind, step)
			if rerr != nil {
				return nil, rerr
			}
			resStatus := "error"
			if status == 3 {
				resStatus = "ok"
			}
			events = append(events, protocol.TranscriptEvent{
				Kind: "tool_result",
				Payload: mustJSON(map[string]any{
					"call_id":   callID,
					"tool_name": name,
					"result":    protocol.RedactText(resText),
					"status":    resStatus,
				}),
			})
		}

	case 17:
		body, berr := protoSubmessage(step, 24)
		if berr != nil {
			return nil, berr
		}
		if flag, _ := protoOneVarint(body, 5); flag != 0 {
			errMsg, _ := protoSubmessage(body, 3)
			if text, _ := protoText(errMsg, 1); text != "" {
				text = protocol.RedactText(text)
				if len(text) > 4000 {
					text = text[:4000]
				}
				events = append(events, protocol.TranscriptEvent{
					Kind: "assistant_message",
					Payload: mustJSON(map[string]any{
						"text":         text,
						"message_id":   deterministicEventID(token, fmt.Sprintf("%d", index), "error"),
						"content_mode": "snapshot",
						"is_complete":  true,
					}),
				})
			}
		}

	case 1, 2, 23, 98, 101:
		// Known internal/metadata step kinds with no user-visible events.

	default:
		// Unknown/newer protobuf step kinds are skipped cleanly so a single new step never aborts DB parsing.
		return nil, nil
	}

	for offset := range events {
		events[offset].SessionID = sessionID
		events[offset].EventID = deterministicEventID(token, fmt.Sprintf("%d", index), fmt.Sprintf("%d", offset), events[offset].Kind)
		events[offset].Payload = protocol.RedactJSON(events[offset].Payload)
		if !emittedAt.IsZero() {
			events[offset].EmittedAt = emittedAt
		}
	}

	return events, nil
}

func agyFallbackToolName(kind uint64) string {
	switch kind {
	case 5:
		return "code_action"
	case 7:
		return "grep_search"
	case 8:
		return "view_file"
	case 9:
		return "list_directory"
	case 21:
		return "run_command"
	case 33:
		return "search_web"
	default:
		return "tool"
	}
}

func extractAGYToolResult(kind uint64, step map[protoKey][]protoValue) (string, error) {
	if kind == 132 {
		outer, err := protoSubmessage(step, 140)
		if err != nil {
			return "", err
		}
		inner, err := protoSubmessage(outer, 2)
		if err != nil {
			return "", err
		}
		return protoText(inner, 1)
	}

	fieldMap := map[uint64]uint64{
		5: 10, 7: 13, 8: 14, 9: 15, 21: 28, 33: 42,
	}
	body, err := protoSubmessage(step, fieldMap[kind])
	if err != nil {
		return "", err
	}

	switch kind {
	case 8:
		return protoText(body, 4)
	case 7:
		return protoText(body, 3)
	case 9:
		var lines []string
		for _, row := range body[protoKey{number: 3, wire: 2}] {
			sub, serr := parseProtoFields(row.bytes)
			if serr != nil {
				return "", serr
			}
			if t, _ := protoText(sub, 1); t != "" {
				lines = append(lines, t)
			}
		}
		return strings.Join(lines, "\n"), nil
	case 21:
		if sub, serr := protoSubmessage(body, 26); serr == nil {
			if t, _ := protoText(sub, 1); t != "" {
				return t, nil
			}
		}
		if sub, serr := protoSubmessage(body, 21); serr == nil {
			if t, _ := protoText(sub, 1); t != "" {
				return t, nil
			}
		}
		var parts []string
		if s4, _ := protoText(body, 4); s4 != "" {
			parts = append(parts, s4)
		}
		if s5, _ := protoText(body, 5); s5 != "" {
			parts = append(parts, s5)
		}
		return strings.Join(parts, "\n"), nil
	case 33:
		return protoText(body, 5)
	default:
		return protoText(body, 26)
	}
}

func mustJSON(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		return json.RawMessage(`{}`)
	}
	return b
}
