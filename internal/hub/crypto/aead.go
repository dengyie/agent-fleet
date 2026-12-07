package crypto

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
)

const KeySize = 32

var (
	ErrInvalidKey        = errors.New("invalid encryption key")
	ErrInvalidCiphertext = errors.New("invalid ciphertext")
)

// KeyRing holds a 32-byte AES-256-GCM key and its initialized AEAD cipher.
type KeyRing struct {
	key  [KeySize]byte
	aead cipher.AEAD
}

// NewKeyRing constructs a KeyRing from a 32-byte key slice.
func NewKeyRing(key []byte) (*KeyRing, error) {
	if len(key) != KeySize {
		return nil, fmt.Errorf("%w: expected %d bytes, got %d", ErrInvalidKey, KeySize, len(key))
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, fmt.Errorf("create aes cipher: %w", err)
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, fmt.Errorf("create gcm: %w", err)
	}
	kr := &KeyRing{aead: aead}
	copy(kr.key[:], key)
	return kr, nil
}

// LoadOrCreateKeyRing loads an existing 32-byte key from path or atomically
// generates and writes a new 32-byte random key with 0600 permissions on POSIX.
func LoadOrCreateKeyRing(path string) (*KeyRing, error) {
	raw, err := os.ReadFile(path)
	if err == nil {
		return NewKeyRing(raw)
	}
	if !os.IsNotExist(err) {
		return nil, fmt.Errorf("read key file: %w", err)
	}

	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, fmt.Errorf("mkdir key dir: %w", err)
	}

	key := make([]byte, KeySize)
	if _, err := io.ReadFull(rand.Reader, key); err != nil {
		return nil, fmt.Errorf("generate random key: %w", err)
	}

	kr, err := NewKeyRing(key)
	if err != nil {
		return nil, err
	}

	tmpFile, err := os.CreateTemp(dir, ".keyring-*.tmp")
	if err != nil {
		return nil, fmt.Errorf("create temp key file: %w", err)
	}
	tmpPath := tmpFile.Name()
	cleanupTmp := true
	defer func() {
		if cleanupTmp {
			_ = os.Remove(tmpPath)
		}
	}()

	if runtime.GOOS != "windows" {
		if err := tmpFile.Chmod(0o600); err != nil {
			_ = tmpFile.Close()
			return nil, fmt.Errorf("chmod temp key file: %w", err)
		}
	}
	if _, err := tmpFile.Write(key); err != nil {
		_ = tmpFile.Close()
		return nil, fmt.Errorf("write temp key file: %w", err)
	}
	if err := tmpFile.Sync(); err != nil {
		_ = tmpFile.Close()
		return nil, fmt.Errorf("sync temp key file: %w", err)
	}
	if err := tmpFile.Close(); err != nil {
		return nil, fmt.Errorf("close temp key file: %w", err)
	}

	if err := os.Rename(tmpPath, path); err != nil {
		return nil, fmt.Errorf("rename key file: %w", err)
	}
	cleanupTmp = false
	if runtime.GOOS != "windows" {
		_ = os.Chmod(path, 0o600)
	}
	return kr, nil
}

// Encrypt encrypts plaintext using AES-256-GCM with a random 12-byte nonce prefix and optional AAD.
func (k *KeyRing) Encrypt(plaintext []byte, aad string) ([]byte, error) {
	if k == nil || k.aead == nil {
		return nil, ErrInvalidKey
	}
	nonceSize := k.aead.NonceSize()
	out := make([]byte, nonceSize, nonceSize+len(plaintext)+k.aead.Overhead())
	if _, err := io.ReadFull(rand.Reader, out); err != nil {
		return nil, fmt.Errorf("generate nonce: %w", err)
	}
	var aadBytes []byte
	if aad != "" {
		aadBytes = []byte(aad)
	}
	return k.aead.Seal(out, out[:nonceSize], plaintext, aadBytes), nil
}

// Decrypt authenticates and decrypts a nonce-prefixed AES-256-GCM ciphertext with optional AAD.
func (k *KeyRing) Decrypt(ciphertext []byte, aad string) ([]byte, error) {
	if k == nil || k.aead == nil {
		return nil, ErrInvalidKey
	}
	nonceSize := k.aead.NonceSize()
	if len(ciphertext) < nonceSize {
		return nil, ErrInvalidCiphertext
	}
	nonce := ciphertext[:nonceSize]
	sealed := ciphertext[nonceSize:]
	var aadBytes []byte
	if aad != "" {
		aadBytes = []byte(aad)
	}
	plaintext, err := k.aead.Open(nil, nonce, sealed, aadBytes)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrInvalidCiphertext, err)
	}
	return plaintext, nil
}
