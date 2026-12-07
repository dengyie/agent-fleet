package protocol

import (
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestCommandSignVerifyAndReplay(t *testing.T) {
	pub, priv, err := GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	now := time.Now().UTC().Truncate(time.Second)
	payload := CommandPayload{
		CommandID: "cmd-1",
		NodeID:    "node-1",
		SessionID: "sess-1",
		Action:    "ping",
		Args:      json.RawMessage(`{"x":1}`),
		Nonce:     "nonce-abc",
		IssuedAt:  now,
		ExpiresAt: now.Add(5 * time.Minute),
	}
	signed, err := SignCommand(priv, payload)
	if err != nil {
		t.Fatalf("SignCommand: %v", err)
	}
	nonces := NewNonceCache(time.Minute, 100)
	if err := VerifyCommand(pub, signed, now, nonces); err != nil {
		t.Fatalf("VerifyCommand valid failed: %v", err)
	}
	// Replay rejected
	if err := VerifyCommand(pub, signed, now, nonces); err != ErrNonceReplay {
		t.Fatalf("expected ErrNonceReplay, got %v", err)
	}
	// Tampered payload rejected
	tampered := signed
	tampered.Payload.Action = "rm"
	if err := VerifyCommand(pub, tampered, now, nil); err != ErrInvalidSignature {
		t.Fatalf("expected ErrInvalidSignature, got %v", err)
	}
	// Expired rejected
	if err := VerifyCommand(pub, signed, now.Add(10*time.Minute), nil); err != ErrExpiredCommand {
		t.Fatalf("expected ErrExpiredCommand, got %v", err)
	}
}

func TestHandshakeAndKeyPersistence(t *testing.T) {
	dir := t.TempDir()
	keyPath := filepath.Join(dir, "node.key")
	pub, priv, err := LoadOrCreatePrivateKey(keyPath)
	if err != nil {
		t.Fatalf("LoadOrCreatePrivateKey: %v", err)
	}
	pub2, priv2, err := LoadOrCreatePrivateKey(keyPath)
	if err != nil || string(pub) != string(pub2) || string(priv) != string(priv2) {
		t.Fatalf("key reload mismatch: %v", err)
	}
	now := time.Now().UTC()
	sig, err := SignHandshake(priv, "node-a", now, "n1")
	if err != nil {
		t.Fatalf("SignHandshake: %v", err)
	}
	nonces := NewNonceCache(time.Minute, 100)
	if err := VerifyHandshake(pub, "node-a", now.Unix(), "n1", sig, now, nonces); err != nil {
		t.Fatalf("VerifyHandshake: %v", err)
	}
	if err := VerifyHandshake(pub, "node-a", now.Unix(), "n1", sig, now, nonces); err != ErrNonceReplay {
		t.Fatalf("expected ErrNonceReplay, got %v", err)
	}
}

func TestRedactTextAndJSON(t *testing.T) {
	in := "Authorization: Bearer super_secret_token_value OPENAI_API_KEY=sk-proj-1234567890abcdef123456 ghp_1234567890abcdefghij123456 AKIAIOSFODNN7EXAMPLE"
	out := RedactText(in)
	for _, secret := range []string{"super_secret_token_value", "sk-proj-1234567890abcdef123456", "ghp_1234567890abcdefghij123456", "AKIAIOSFODNN7EXAMPLE"} {
		if strings.Contains(out, secret) {
			t.Fatalf("secret leaked in redacted text: %s -> %s", secret, out)
		}
	}
	raw := json.RawMessage(`{"text":"my token is ghp_1234567890abcdefghij123456"}`)
	redactedJSON := string(RedactJSON(raw))
	if strings.Contains(redactedJSON, "ghp_") {
		t.Fatalf("secret leaked in JSON: %s", redactedJSON)
	}
}

func TestFrameRoundtrip(t *testing.T) {
	f, err := NewFrame(FramePing, "id-1", map[string]string{"ok": "yes"})
	if err != nil {
		t.Fatalf("NewFrame: %v", err)
	}
	b, err := EncodeFrame(f)
	if err != nil {
		t.Fatalf("EncodeFrame: %v", err)
	}
	decoded, err := DecodeFrame(b)
	if err != nil {
		t.Fatalf("DecodeFrame: %v", err)
	}
	if decoded.Type != FramePing || decoded.ID != "id-1" {
		t.Fatalf("unexpected decoded frame: %+v", decoded)
	}
}
