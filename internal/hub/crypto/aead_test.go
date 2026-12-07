package crypto

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func TestLoadOrCreateKeyRing(t *testing.T) {
	dir := t.TempDir()
	keyPath := filepath.Join(dir, "nested", "master.key")

	kr1, err := LoadOrCreateKeyRing(keyPath)
	if err != nil {
		t.Fatalf("LoadOrCreateKeyRing create failed: %v", err)
	}

	info, err := os.Stat(keyPath)
	if err != nil {
		t.Fatalf("stat key file: %v", err)
	}
	if info.Size() != KeySize {
		t.Fatalf("expected key size %d, got %d", KeySize, info.Size())
	}
	if runtime.GOOS != "windows" && info.Mode().Perm() != 0o600 {
		t.Fatalf("expected permissions 0600, got %o", info.Mode().Perm())
	}

	ct, err := kr1.Encrypt([]byte("secret-payload"), "settings:api_key")
	if err != nil {
		t.Fatalf("encrypt failed: %v", err)
	}

	kr2, err := LoadOrCreateKeyRing(keyPath)
	if err != nil {
		t.Fatalf("LoadOrCreateKeyRing reload failed: %v", err)
	}

	pt, err := kr2.Decrypt(ct, "settings:api_key")
	if err != nil {
		t.Fatalf("decrypt with reloaded keyring failed: %v", err)
	}
	if !bytes.Equal(pt, []byte("secret-payload")) {
		t.Fatalf("unexpected plaintext: %q", pt)
	}
}

func TestEncryptDecryptAndAAD(t *testing.T) {
	kr, err := LoadOrCreateKeyRing(filepath.Join(t.TempDir(), "master.key"))
	if err != nil {
		t.Fatalf("LoadOrCreateKeyRing: %v", err)
	}

	plain := []byte("super sensitive token value")
	ct1, err := kr.Encrypt(plain, "provider:openai")
	if err != nil {
		t.Fatalf("encrypt 1: %v", err)
	}
	ct2, err := kr.Encrypt(plain, "provider:openai")
	if err != nil {
		t.Fatalf("encrypt 2: %v", err)
	}
	if bytes.Equal(ct1, ct2) {
		t.Fatal("expected random nonces to produce distinct ciphertexts")
	}

	if _, err := kr.Decrypt(ct1, "provider:anthropic"); !errors.Is(err, ErrInvalidCiphertext) {
		t.Fatalf("expected ErrInvalidCiphertext for wrong AAD, got %v", err)
	}

	tampered := append([]byte(nil), ct1...)
	tampered[len(tampered)-1] ^= 0xff
	if _, err := kr.Decrypt(tampered, "provider:openai"); !errors.Is(err, ErrInvalidCiphertext) {
		t.Fatalf("expected ErrInvalidCiphertext for tampered ciphertext, got %v", err)
	}

	if _, err := kr.Decrypt([]byte("short"), ""); !errors.Is(err, ErrInvalidCiphertext) {
		t.Fatalf("expected ErrInvalidCiphertext for short ciphertext, got %v", err)
	}

	// Empty plaintext + empty AAD round-trip.
	emptyCT, err := kr.Encrypt(nil, "")
	if err != nil {
		t.Fatalf("encrypt empty: %v", err)
	}
	emptyPT, err := kr.Decrypt(emptyCT, "")
	if err != nil {
		t.Fatalf("decrypt empty: %v", err)
	}
	if len(emptyPT) != 0 {
		t.Fatalf("expected empty plaintext, got %q", emptyPT)
	}
}

func TestLoadOrCreateKeyRingRejectsInvalidLength(t *testing.T) {
	keyPath := filepath.Join(t.TempDir(), "bad.key")
	if err := os.WriteFile(keyPath, []byte("too-short"), 0o600); err != nil {
		t.Fatalf("write bad key: %v", err)
	}
	if _, err := LoadOrCreateKeyRing(keyPath); !errors.Is(err, ErrInvalidKey) {
		t.Fatalf("expected ErrInvalidKey, got %v", err)
	}
}
