package auth

import (
	"crypto/rand"
	"crypto/sha1"
	"crypto/sha256"
	"crypto/sha512"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"hash"
	"strconv"
	"strings"

	"golang.org/x/crypto/bcrypt"
	"golang.org/x/crypto/pbkdf2"
	"golang.org/x/crypto/scrypt"
)

const (
	defaultScryptN          = 32768
	defaultScryptR          = 8
	defaultScryptP          = 1
	maxScryptN              = 1 << 20
	maxScryptRP             = 64
	maxScryptMemoryUnits    = 1 << 21 // 128 * N * r <= 256 MiB
	defaultPBKDF2Iterations = 600000
	maxPBKDF2Iterations     = 10_000_000
	maxDerivedKeyBytes      = 256
)

// HashPassword hashes a plaintext password with bcrypt.
func HashPassword(password string) (string, error) {
	if password == "" {
		return "", errors.New("password must not be empty")
	}
	hash, err := bcrypt.GenerateFromPassword([]byte(password), bcrypt.DefaultCost)
	if err != nil {
		return "", fmt.Errorf("hash password: %w", err)
	}
	return string(hash), nil
}

// VerifyPassword checks whether plaintext password matches a v6 bcrypt hash
// ($2a$/$2b$/$2y$) or a legacy v5 Werkzeug hash (scrypt / pbkdf2).
func VerifyPassword(hash, password string) bool {
	if hash == "" || password == "" {
		return false
	}
	if isBcryptHash(hash) {
		return bcrypt.CompareHashAndPassword([]byte(hash), []byte(password)) == nil
	}
	return verifyLegacyWerkzeugHash(hash, password)
}

// NeedsRehash reports whether a stored password hash is a non-bcrypt legacy hash
// that should be upgraded to bcrypt on next successful login.
func NeedsRehash(hash string) bool {
	return hash != "" && !isBcryptHash(hash)
}

func isBcryptHash(hash string) bool {
	return strings.HasPrefix(hash, "$2a$") ||
		strings.HasPrefix(hash, "$2b$") ||
		strings.HasPrefix(hash, "$2y$")
}

func verifyLegacyWerkzeugHash(stored, password string) bool {
	parts := strings.Split(stored, "$")
	if len(parts) != 3 {
		return false
	}
	method, salt, hexDigest := parts[0], parts[1], parts[2]
	if method == "" || salt == "" || hexDigest == "" {
		return false
	}
	expected, err := hex.DecodeString(hexDigest)
	if err != nil || len(expected) == 0 || len(expected) > maxDerivedKeyBytes {
		return false
	}

	switch {
	case method == "scrypt" || strings.HasPrefix(method, "scrypt:"):
		return verifyWerkzeugScrypt(method, salt, password, expected)
	case strings.HasPrefix(method, "pbkdf2:"):
		return verifyWerkzeugPBKDF2(method, salt, password, expected)
	default:
		return false
	}
}

func verifyWerkzeugScrypt(method, salt, password string, expected []byte) bool {
	n, r, p := defaultScryptN, defaultScryptR, defaultScryptP
	if method != "scrypt" {
		params := strings.Split(method, ":")
		if len(params) != 4 || params[0] != "scrypt" {
			return false
		}
		var err error
		if n, err = strconv.Atoi(params[1]); err != nil {
			return false
		}
		if r, err = strconv.Atoi(params[2]); err != nil {
			return false
		}
		if p, err = strconv.Atoi(params[3]); err != nil {
			return false
		}
	}
	if n <= 1 || n > maxScryptN || (n&(n-1)) != 0 {
		return false
	}
	if r < 1 || r > maxScryptRP || p < 1 || p > maxScryptRP {
		return false
	}
	if uint64(n)*uint64(r) > maxScryptMemoryUnits {
		return false
	}
	dk, err := scrypt.Key([]byte(password), []byte(salt), n, r, p, len(expected))
	if err != nil {
		return false
	}
	return subtle.ConstantTimeCompare(dk, expected) == 1
}

func verifyWerkzeugPBKDF2(method, salt, password string, expected []byte) bool {
	params := strings.Split(method, ":")
	if len(params) != 2 && len(params) != 3 {
		return false
	}
	if params[0] != "pbkdf2" {
		return false
	}
	hashFn := pbkdf2HashFunc(params[1])
	if hashFn == nil {
		return false
	}
	iters := defaultPBKDF2Iterations
	if len(params) == 3 {
		parsed, err := strconv.Atoi(params[2])
		if err != nil || parsed < 1 || parsed > maxPBKDF2Iterations {
			return false
		}
		iters = parsed
	}
	if len(expected) != hashFn().Size() {
		return false
	}
	dk := pbkdf2.Key([]byte(password), []byte(salt), iters, len(expected), hashFn)
	return subtle.ConstantTimeCompare(dk, expected) == 1
}

func pbkdf2HashFunc(name string) func() hash.Hash {
	switch strings.ToLower(strings.TrimSpace(name)) {
	case "sha256":
		return sha256.New
	case "sha512":
		return sha512.New
	case "sha1":
		return sha1.New
	default:
		return nil
	}
}

// HashToken computes the lowercase hex SHA-256 digest of a raw secret or token.
func HashToken(raw string) string {
	sum := sha256.Sum256([]byte(raw))
	return hex.EncodeToString(sum[:])
}

// GenerateToken generates nBytes of cryptographically random data encoded as URL-safe base64 without padding.
func GenerateToken(nBytes int) (string, error) {
	if nBytes <= 0 {
		nBytes = 32
	}
	buf := make([]byte, nBytes)
	if _, err := rand.Read(buf); err != nil {
		return "", fmt.Errorf("generate random token: %w", err)
	}
	return base64.RawURLEncoding.EncodeToString(buf), nil
}
