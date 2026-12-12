package auth

import (
	"crypto/sha1"
	"crypto/sha256"
	"crypto/sha512"
	"encoding/hex"
	"fmt"
	"hash"
	"strings"
	"testing"

	"golang.org/x/crypto/bcrypt"
	"golang.org/x/crypto/pbkdf2"
	"golang.org/x/crypto/scrypt"
)

func makeWerkzeugScryptHash(t *testing.T, n, r, p int, salt, password string) string {
	t.Helper()
	dk, err := scrypt.Key([]byte(password), []byte(salt), n, r, p, 64)
	if err != nil {
		t.Fatalf("scrypt.Key: %v", err)
	}
	return fmt.Sprintf("scrypt:%d:%d:%d$%s$%s", n, r, p, salt, hex.EncodeToString(dk))
}

func makeWerkzeugPBKDF2Hash(t *testing.T, alg string, hashFn func() hash.Hash, iters int, salt, password string) string {
	t.Helper()
	dk := pbkdf2.Key([]byte(password), []byte(salt), iters, hashFn().Size(), hashFn)
	return fmt.Sprintf("pbkdf2:%s:%d$%s$%s", alg, iters, salt, hex.EncodeToString(dk))
}

func TestVerifyPasswordBcryptAndNeedsRehash(t *testing.T) {
	pw := "correct-horse-battery-staple"
	hash, err := HashPassword(pw)
	if err != nil {
		t.Fatalf("HashPassword: %v", err)
	}
	if !strings.HasPrefix(hash, "$2a$") && !strings.HasPrefix(hash, "$2b$") {
		t.Fatalf("unexpected bcrypt prefix: %q", hash)
	}
	if !VerifyPassword(hash, pw) {
		t.Fatalf("VerifyPassword failed for valid bcrypt hash")
	}
	if VerifyPassword(hash, "wrong-password") {
		t.Fatalf("VerifyPassword unexpectedly succeeded for wrong password")
	}
	if NeedsRehash(hash) {
		t.Fatalf("NeedsRehash(%q) = true, want false", hash)
	}

	// Verify $2b$ and $2y$ prefixes are also accepted without rehash.
	bHash := "$2b$" + strings.TrimPrefix(hash, "$2a$")
	if !VerifyPassword(bHash, pw) || NeedsRehash(bHash) {
		t.Fatalf("expected $2b$ hash to verify and not need rehash")
	}
	yHash := "$2y$" + strings.TrimPrefix(hash, "$2a$")
	if !VerifyPassword(yHash, pw) || NeedsRehash(yHash) {
		t.Fatalf("expected $2y$ hash to verify and not need rehash")
	}

	if b, err := bcrypt.GenerateFromPassword([]byte(pw), bcrypt.MinCost); err != nil {
		t.Fatalf("GenerateFromPassword MinCost: %v", err)
	} else if !VerifyPassword(string(b), pw) || NeedsRehash(string(b)) {
		t.Fatalf("expected valid bcrypt hash to verify without legacy rehash flag")
	}
}

func TestVerifyPasswordLegacyWerkzeugFormats(t *testing.T) {
	pw := "v5-legacy-passphrase-123"

	scryptHash := makeWerkzeugScryptHash(t, 32768, 8, 1, "AbCdEfGh12345678", pw)
	if !VerifyPassword(scryptHash, pw) {
		t.Fatalf("VerifyPassword failed for Werkzeug scrypt:32768:8:1")
	}
	if VerifyPassword(scryptHash, "wrong") {
		t.Fatalf("VerifyPassword unexpectedly matched wrong password for scrypt")
	}
	if !NeedsRehash(scryptHash) {
		t.Fatalf("NeedsRehash(%q) = false, want true", scryptHash)
	}

	// Parameterless "scrypt$salt$hex" uses default 32768:8:1.
	dkDefault, err := scrypt.Key([]byte(pw), []byte("saltsalt"), 32768, 8, 1, 64)
	if err != nil {
		t.Fatalf("scrypt default: %v", err)
	}
	scryptDefaultHash := fmt.Sprintf("scrypt$saltsalt$%s", hex.EncodeToString(dkDefault))
	if !VerifyPassword(scryptDefaultHash, pw) {
		t.Fatalf("VerifyPassword failed for parameterless scrypt")
	}
	if !NeedsRehash(scryptDefaultHash) {
		t.Fatalf("NeedsRehash = false for parameterless scrypt, want true")
	}

	// PBKDF2 SHA-256 (explicit iterations)
	pbkdf2SHA256 := makeWerkzeugPBKDF2Hash(t, "sha256", sha256.New, 260000, "salt256", pw)
	if !VerifyPassword(pbkdf2SHA256, pw) {
		t.Fatalf("VerifyPassword failed for pbkdf2:sha256:260000")
	}
	if VerifyPassword(pbkdf2SHA256, "wrong") {
		t.Fatalf("VerifyPassword matched wrong password for pbkdf2:sha256")
	}
	if !NeedsRehash(pbkdf2SHA256) {
		t.Fatalf("NeedsRehash = false for pbkdf2:sha256, want true")
	}

	// PBKDF2 SHA-256 (default iterations omitted)
	dkDefaultPBKDF2 := pbkdf2.Key([]byte(pw), []byte("saltdef"), defaultPBKDF2Iterations, sha256.Size, sha256.New)
	pbkdf2Default := fmt.Sprintf("pbkdf2:sha256$saltdef$%s", hex.EncodeToString(dkDefaultPBKDF2))
	if !VerifyPassword(pbkdf2Default, pw) || !NeedsRehash(pbkdf2Default) {
		t.Fatalf("VerifyPassword/NeedsRehash failed for default-iteration pbkdf2:sha256")
	}

	// PBKDF2 SHA-512 and SHA-1
	pbkdf2SHA512 := makeWerkzeugPBKDF2Hash(t, "sha512", sha512.New, 10000, "salt512", pw)
	if !VerifyPassword(pbkdf2SHA512, pw) || !NeedsRehash(pbkdf2SHA512) {
		t.Fatalf("VerifyPassword failed for pbkdf2:sha512")
	}
	pbkdf2SHA1 := makeWerkzeugPBKDF2Hash(t, "sha1", sha1.New, 10000, "salt1", pw)
	if !VerifyPassword(pbkdf2SHA1, pw) || !NeedsRehash(pbkdf2SHA1) {
		t.Fatalf("VerifyPassword failed for pbkdf2:sha1")
	}
}

func TestVerifyPasswordRejectsMalformedAndEmpty(t *testing.T) {
	if NeedsRehash("") {
		t.Fatalf("NeedsRehash(\"\") = true, want false")
	}

	invalidHashes := []string{
		"",
		"not-a-hash",
		"scrypt:32768:8:1$onlytwo",
		"scrypt:32768:8:1$$abcd",
		"scrypt:32768:8:1$salt$nothex!",
		"scrypt:0:8:1$salt$abcd",
		"scrypt:12345:8:1$salt$abcd",      // N not power of 2
		"scrypt:1048576:64:1$salt$abcd",   // excessive N*r memory
		"scrypt:16:0:1$salt$abcd",         // r == 0
		"scrypt:16:8:0$salt$abcd",         // p == 0
		"scrypt:16:8$salt$abcd",           // wrong param count
		"pbkdf2:md5:1000$salt$abcd",       // unsupported digest
		"pbkdf2:sha256:0$salt$abcd",       // 0 iterations
		"pbkdf2:sha256:99999999$s$abcd",   // excessive iterations
		"pbkdf2:sha256:100$salt$deadbeef", // wrong digest length
		"argon2id$salt$abcd",              // unknown algorithm
		"$2a$10$short",                    // truncated bcrypt
	}

	for _, h := range invalidHashes {
		if VerifyPassword(h, "some-password") {
			t.Fatalf("VerifyPassword(%q, ...) unexpectedly returned true", h)
		}
	}
	if VerifyPassword(makeWerkzeugPBKDF2Hash(t, "sha256", sha256.New, 1000, "s", "pw"), "") {
		t.Fatalf("VerifyPassword with empty password unexpectedly returned true")
	}
}
