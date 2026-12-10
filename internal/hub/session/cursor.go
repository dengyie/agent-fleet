package session

import (
	"crypto/hmac"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"strings"
)

const maxCursorBytes = 2048

var ErrInvalidCursor = errors.New("invalid session cursor")

type CursorCodec struct{ key [32]byte }

type cursorPayload struct {
	Version       int    `json:"v"`
	Kind          string `json:"k"`
	SessionID     string `json:"s,omitempty"`
	Generation    string `json:"g"`
	Position      int64  `json:"p,omitempty"`
	Snapshot      int64  `json:"h,omitempty"`
	Source        string `json:"n,omitempty"`
	LivePosition  int64  `json:"l,omitempty"`
	BeforeSeq     int64  `json:"b,omitempty"`
	BeforeEventID string `json:"i,omitempty"`
}

func NewCursorCodec(secret []byte) (*CursorCodec, error) {
	if len(secret) < 32 {
		return nil, errors.New("cursor signing key must contain at least 32 bytes")
	}
	derive := hmac.New(sha256.New, secret)
	_, _ = derive.Write([]byte("agent-fleet/native-session-cursor/key/v1\x00"))
	c := &CursorCodec{}
	copy(c.key[:], derive.Sum(nil))
	return c, nil
}

func (c *CursorCodec) EncodeEvent(sessionID, generation string, position int64) (string, error) {
	return c.encode(cursorPayload{Version: 1, Kind: "event", SessionID: sessionID, Generation: generation, Position: position})
}

func (c *CursorCodec) EncodeBefore(sessionID, generation string, position int64, source string, livePosition, beforeSeq int64, beforeEventID string) (string, error) {
	return c.encode(cursorPayload{Version: 1, Kind: "before", SessionID: sessionID, Generation: generation, Position: position, Source: source, LivePosition: livePosition, BeforeSeq: beforeSeq, BeforeEventID: beforeEventID})
}

func (c *CursorCodec) EncodeAfter(sessionID, generation string, position int64) (string, error) {
	return c.encode(cursorPayload{Version: 1, Kind: "after", SessionID: sessionID, Generation: generation, Position: position})
}

func (c *CursorCodec) EncodeDirectory(generation string, snapshot, last int64) (string, error) {
	return c.encode(cursorPayload{Version: 1, Kind: "directory", Generation: generation, Snapshot: snapshot, Position: last})
}

func (c *CursorCodec) Decode(raw, kind, sessionID, generation string) (cursorPayload, error) {
	if len(raw) == 0 || len(raw) > maxCursorBytes {
		return cursorPayload{}, ErrInvalidCursor
	}
	parts := strings.Split(raw, ".")
	if len(parts) != 2 {
		return cursorPayload{}, ErrInvalidCursor
	}
	payloadBytes, err := base64.RawURLEncoding.DecodeString(parts[0])
	if err != nil || len(payloadBytes) > maxCursorBytes {
		return cursorPayload{}, ErrInvalidCursor
	}
	sig, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return cursorPayload{}, ErrInvalidCursor
	}
	mac := hmac.New(sha256.New, c.key[:])
	_, _ = mac.Write([]byte("agent-fleet/native-session-cursor/v1\x00"))
	_, _ = mac.Write(payloadBytes)
	if !hmac.Equal(sig, mac.Sum(nil)) {
		return cursorPayload{}, ErrInvalidCursor
	}
	var p cursorPayload
	if err := json.Unmarshal(payloadBytes, &p); err != nil || !validCursorPayload(p, kind) {
		return cursorPayload{}, ErrInvalidCursor
	}
	if kind != "directory" && p.SessionID != sessionID {
		return cursorPayload{}, ErrInvalidCursor
	}
	if generation != "" && p.Generation != generation {
		return cursorPayload{}, ErrCursorExpired
	}
	return p, nil
}

func (c *CursorCodec) encode(p cursorPayload) (string, error) {
	if c == nil || !validCursorPayload(p, p.Kind) {
		return "", ErrInvalidCursor
	}
	b, err := json.Marshal(p)
	if err != nil {
		return "", err
	}
	mac := hmac.New(sha256.New, c.key[:])
	_, _ = mac.Write([]byte("agent-fleet/native-session-cursor/v1\x00"))
	_, _ = mac.Write(b)
	out := base64.RawURLEncoding.EncodeToString(b) + "." + base64.RawURLEncoding.EncodeToString(mac.Sum(nil))
	if len(out) > maxCursorBytes {
		return "", ErrInvalidCursor
	}
	return out, nil
}

func unsafeSourceCursor(source string) bool {
	if len(source) > 512 || strings.ContainsAny(source, "/\\\r\n") {
		return true
	}
	lower := strings.ToLower(source)
	for _, marker := range []string{"bearer ", "token=", "password=", "secret=", "oauth", "credential"} {
		if strings.Contains(lower, marker) {
			return true
		}
	}
	return false
}

func validCursorPayload(p cursorPayload, kind string) bool {
	if p.Version != 1 || p.Kind != kind || p.Generation == "" || p.Position < 0 || p.Snapshot < 0 ||
		p.LivePosition < 0 || p.BeforeSeq < 0 || len(p.Source) > 512 || unsafeSourceCursor(p.Source) || !safeEventHint(p.BeforeEventID) {
		return false
	}
	if kind != "event" && kind != "before" && kind != "after" && kind != "directory" {
		return false
	}
	if kind == "directory" {
		return p.SessionID == "" && p.Source == "" && p.LivePosition == 0 && p.BeforeSeq == 0 && p.BeforeEventID == "" && p.Snapshot > 0 && p.Position > 0 && p.Position <= p.Snapshot
	}
	if p.SessionID == "" || p.Snapshot != 0 {
		return false
	}
	if kind != "before" && (p.Source != "" || p.LivePosition != 0 || p.BeforeSeq != 0 || p.BeforeEventID != "") {
		return false
	}
	return true
}

func safeEventHint(value string) bool {
	if len(value) > 256 || strings.ContainsAny(value, "/\\\r\n\x00") {
		return false
	}
	lower := strings.ToLower(value)
	for _, marker := range []string{"bearer ", "token=", "password=", "secret=", "oauth", "credential"} {
		if strings.Contains(lower, marker) {
			return false
		}
	}
	return true
}

var ErrCursorExpired = errors.New("session cursor generation expired")
