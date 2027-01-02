package protocol

import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"sync"
	"time"
)

const (
	DefaultMaxClockSkew = 60 * time.Second
	DefaultNonceTTL     = 10 * time.Minute
	DefaultMaxNonces    = 10000
)

var (
	ErrInvalidSignature = errors.New("invalid_signature")
	ErrExpiredCommand   = errors.New("expired_command")
	ErrClockSkew        = errors.New("clock_skew")
	ErrNonceReplay      = errors.New("nonce_replay")
	ErrInvalidKey       = errors.New("invalid_key")
)

func GenerateKeyPair() (ed25519.PublicKey, ed25519.PrivateKey, error) {
	return ed25519.GenerateKey(rand.Reader)
}

func EncodePublicKey(pub ed25519.PublicKey) string {
	return base64.StdEncoding.EncodeToString(pub)
}

func DecodePublicKey(s string) (ed25519.PublicKey, error) {
	b, err := base64.StdEncoding.DecodeString(s)
	if err != nil || len(b) != ed25519.PublicKeySize {
		return nil, ErrInvalidKey
	}
	return ed25519.PublicKey(b), nil
}

func SavePrivateKey(path string, priv ed25519.PrivateKey) error {
	if len(priv) != ed25519.PrivateKeySize {
		return ErrInvalidKey
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return fmt.Errorf("mkdir key dir: %w", err)
	}
	encoded := base64.StdEncoding.EncodeToString(priv) + "\n"
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, []byte(encoded), 0o600); err != nil {
		return fmt.Errorf("write temp key: %w", err)
	}
	if runtime.GOOS != "windows" {
		_ = os.Chmod(tmp, 0o600)
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("rename key: %w", err)
	}
	return nil
}

func LoadPrivateKey(path string) (ed25519.PrivateKey, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	// Strip whitespace/newlines
	var cleaned []byte
	for _, c := range raw {
		if c != '\n' && c != '\r' && c != ' ' && c != '\t' {
			cleaned = append(cleaned, c)
		}
	}
	b, err := base64.StdEncoding.DecodeString(string(cleaned))
	if err != nil || len(b) != ed25519.PrivateKeySize {
		return nil, ErrInvalidKey
	}
	return ed25519.PrivateKey(b), nil
}

func LoadOrCreatePrivateKey(path string) (ed25519.PublicKey, ed25519.PrivateKey, error) {
	priv, err := LoadPrivateKey(path)
	if err == nil {
		pub := priv.Public().(ed25519.PublicKey)
		return pub, priv, nil
	}
	if !os.IsNotExist(err) {
		return nil, nil, err
	}
	pub, priv, err := GenerateKeyPair()
	if err != nil {
		return nil, nil, err
	}
	if err := SavePrivateKey(path, priv); err != nil {
		return nil, nil, err
	}
	return pub, priv, nil
}

func canonicalCommandBytes(p CommandPayload) ([]byte, error) {
	// Normalize timestamps to UTC RFC3339Nano and compact JSON deterministically.
	normalized := struct {
		CommandID string          `json:"command_id"`
		NodeID    string          `json:"node_id"`
		SessionID string          `json:"session_id,omitempty"`
		Action    string          `json:"action"`
		Args      json.RawMessage `json:"args,omitempty"`
		Nonce     string          `json:"nonce"`
		IssuedAt  string          `json:"issued_at"`
		ExpiresAt string          `json:"expires_at"`
	}{
		CommandID: p.CommandID,
		NodeID:    p.NodeID,
		SessionID: p.SessionID,
		Action:    p.Action,
		Args:      p.Args,
		Nonce:     p.Nonce,
		IssuedAt:  p.IssuedAt.UTC().Format(time.RFC3339Nano),
		ExpiresAt: p.ExpiresAt.UTC().Format(time.RFC3339Nano),
	}
	return json.Marshal(normalized)
}

func SignCommand(priv ed25519.PrivateKey, payload CommandPayload) (SignedCommand, error) {
	if len(priv) != ed25519.PrivateKeySize {
		return SignedCommand{}, ErrInvalidKey
	}
	msg, err := canonicalCommandBytes(payload)
	if err != nil {
		return SignedCommand{}, err
	}
	sig := ed25519.Sign(priv, msg)
	return SignedCommand{
		Payload:   payload,
		Signature: base64.StdEncoding.EncodeToString(sig),
	}, nil
}

func VerifyCommand(pub ed25519.PublicKey, cmd SignedCommand, now time.Time, nonces *NonceCache) error {
	if len(pub) != ed25519.PublicKeySize {
		return ErrInvalidKey
	}
	sig, err := base64.StdEncoding.DecodeString(cmd.Signature)
	if err != nil || len(sig) != ed25519.SignatureSize {
		return ErrInvalidSignature
	}
	msg, err := canonicalCommandBytes(cmd.Payload)
	if err != nil {
		return ErrInvalidSignature
	}
	if !ed25519.Verify(pub, msg, sig) {
		return ErrInvalidSignature
	}
	if cmd.Payload.IssuedAt.IsZero() || cmd.Payload.ExpiresAt.IsZero() || cmd.Payload.Nonce == "" {
		return ErrInvalidSignature
	}
	if cmd.Payload.IssuedAt.After(now.Add(DefaultMaxClockSkew)) {
		return ErrClockSkew
	}
	if now.After(cmd.Payload.ExpiresAt.Add(DefaultMaxClockSkew)) {
		return ErrExpiredCommand
	}
	if nonces != nil && !nonces.CheckAndRecord(cmd.Payload.Nonce, now) {
		return ErrNonceReplay
	}
	return nil
}

func handshakeMessage(nodeID string, tsUnix int64, nonce string) []byte {
	return []byte("agf-handshake-v1\n" + nodeID + "\n" + strconv.FormatInt(tsUnix, 10) + "\n" + nonce)
}

func SignHandshake(priv ed25519.PrivateKey, nodeID string, ts time.Time, nonce string) (string, error) {
	if len(priv) != ed25519.PrivateKeySize {
		return "", ErrInvalidKey
	}
	sig := ed25519.Sign(priv, handshakeMessage(nodeID, ts.UTC().Unix(), nonce))
	return base64.StdEncoding.EncodeToString(sig), nil
}

func VerifyHandshake(pub ed25519.PublicKey, nodeID string, tsUnix int64, nonce, sigB64 string, now time.Time, nonces *NonceCache) error {
	if len(pub) != ed25519.PublicKeySize {
		return ErrInvalidKey
	}
	if nodeID == "" || nonce == "" {
		return ErrInvalidSignature
	}
	ts := time.Unix(tsUnix, 0).UTC()
	diff := now.UTC().Sub(ts)
	if diff < -DefaultMaxClockSkew || diff > DefaultMaxClockSkew {
		return ErrClockSkew
	}
	sig, err := base64.StdEncoding.DecodeString(sigB64)
	if err != nil || len(sig) != ed25519.SignatureSize {
		return ErrInvalidSignature
	}
	if !ed25519.Verify(pub, handshakeMessage(nodeID, tsUnix, nonce), sig) {
		return ErrInvalidSignature
	}
	if nonces != nil && !nonces.CheckAndRecord("hs:"+nodeID+":"+nonce, now) {
		return ErrNonceReplay
	}
	return nil
}

// NonceCache prevents replay attacks within a bounded memory footprint.
type NonceCache struct {
	mu        sync.Mutex
	ttl       time.Duration
	maxSize   int
	lastPrune time.Time
	seen      map[string]time.Time
}

func NewNonceCache(ttl time.Duration, maxSize int) *NonceCache {
	if ttl <= 0 {
		ttl = DefaultNonceTTL
	}
	if maxSize <= 0 {
		maxSize = DefaultMaxNonces
	}
	return &NonceCache{
		ttl:     ttl,
		maxSize: maxSize,
		seen:    make(map[string]time.Time),
	}
}

func (c *NonceCache) CheckAndRecord(nonce string, now time.Time) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	if _, exists := c.seen[nonce]; exists {
		if exp := c.seen[nonce]; !exp.Before(now.Add(-c.ttl)) {
			return false
		}
		delete(c.seen, nonce)
	}
	if c.lastPrune.IsZero() || now.Sub(c.lastPrune) >= 30*time.Second || len(c.seen) >= c.maxSize {
		cutoff := now.Add(-c.ttl)
		for k, exp := range c.seen {
			if exp.Before(cutoff) {
				delete(c.seen, k)
			}
		}
		c.lastPrune = now
	}
	if len(c.seen) >= c.maxSize {
		// Evict oldest entry to keep cache bounded
		var oldestKey string
		var oldestTime time.Time
		for k, t := range c.seen {
			if oldestKey == "" || t.Before(oldestTime) {
				oldestKey = k
				oldestTime = t
			}
		}
		if oldestKey != "" {
			delete(c.seen, oldestKey)
		}
	}
	c.seen[nonce] = now
	return true
}
