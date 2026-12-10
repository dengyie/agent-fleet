package session

import (
	"strings"
	"testing"
)

func TestCursorCodecIsOpaqueBoundedAndSessionKindGenerationBound(t *testing.T) {
	codec, err := NewCursorCodec([]byte("agent-fleet-session-test-signing-key-v1"))
	if err != nil {
		t.Fatal(err)
	}
	token, err := codec.EncodeBefore("session-a", "generation-a", 42, "adapter-page:older", 39, 7, "vendor-id-7")
	if err != nil {
		t.Fatal(err)
	}
	if len(token) > maxCursorBytes || strings.Contains(token, "session-a") || strings.Contains(token, "adapter-page") {
		t.Fatalf("cursor is oversized or not opaque: %q", token)
	}
	decoded, err := codec.Decode(token, "before", "session-a", "generation-a")
	if err != nil || decoded.Position != 42 || decoded.LivePosition != 39 || decoded.Source != "adapter-page:older" || decoded.BeforeSeq != 7 || decoded.BeforeEventID != "vendor-id-7" {
		t.Fatalf("decoded cursor=%+v err=%v", decoded, err)
	}
	if _, err := codec.Decode(token, "before", "session-b", "generation-a"); err != ErrInvalidCursor {
		t.Fatalf("cross-session cursor error=%v", err)
	}
	if _, err := codec.Decode(token, "after", "session-a", "generation-a"); err != ErrInvalidCursor {
		t.Fatalf("wrong-kind cursor error=%v", err)
	}
	if _, err := codec.Decode(token, "before", "session-a", "generation-b"); err != ErrCursorExpired {
		t.Fatalf("old-generation cursor error=%v", err)
	}
	mutated := token[:len(token)-1] + "A"
	if _, err := codec.Decode(mutated, "before", "session-a", "generation-a"); err != ErrInvalidCursor {
		t.Fatalf("tampered cursor error=%v", err)
	}
}

func TestCursorCodecRejectsUnsafeSourceHintsAndWeakKeys(t *testing.T) {
	if _, err := NewCursorCodec([]byte("short")); err == nil {
		t.Fatal("weak cursor key was accepted")
	}
	codec, err := NewCursorCodec([]byte("agent-fleet-session-test-signing-key-v1"))
	if err != nil {
		t.Fatal(err)
	}
	for _, source := range []string{"/private/path", `C:\Users\mango\secret`, "Bearer abc", "oauth_token=abc", strings.Repeat("x", 513)} {
		if _, err := codec.EncodeBefore("session-a", "generation-a", 2, source, 1, 1, "event"); err == nil {
			t.Fatalf("unsafe source cursor accepted: %q", source)
		}
	}
	if _, err := codec.EncodeDirectory("generation-a", 10, 0); err == nil {
		t.Fatal("directory continuation without last sequence was accepted")
	}
}
