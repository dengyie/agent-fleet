package muse

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"time"
)

const (
	// MaxBodyBytes caps Noise/protobuf frames and Muse HTTP payloads at 8 MiB.
	MaxBodyBytes = 8 * 1024 * 1024
	// MaxWSFrameBytes is the maximum encrypted WebSocket frame size accepted by Muse.
	MaxWSFrameBytes = 65535
	// MaxChunkPayloadBytes is the maximum plaintext chunk payload inside a Noise transport frame.
	MaxChunkPayloadBytes = 65489
	// NoiseProtocolName is the exact Noise handshake suite used by Muse.
	NoiseProtocolName = "Noise_XX_25519_AESGCM_SHA256"
	// MaxNonce is the maximum AES-GCM counter before refusing further operations (matching 2^53 - 1).
	MaxNonce uint64 = (1 << 53) - 1

	maxPendingFrames    = 16
	maxChunkCount       = 256
	partialFrameTimeout = 60 * time.Second
)

var (
	// ErrProtocol indicates malformed wire framing, invalid keys, or AEAD authentication failure.
	ErrProtocol = errors.New("muse protocol error")
	// ErrConfidentialVM indicates the remote Muse VM requires a confidential-VM recovery key.
	ErrConfidentialVM = errors.New("confidential vm requires recovery key")
)

// EncodeVarint encodes an unsigned 64-bit integer using standard protobuf base-128 varint framing.
func EncodeVarint(value uint64) []byte {
	out := make([]byte, 0, 10)
	for value > 127 {
		out = append(out, byte((value&127)|128))
		value >>= 7
	}
	out = append(out, byte(value))
	return out
}

// DecodeVarint decodes one unsigned 64-bit base-128 varint from data and returns its byte length.
func DecodeVarint(data []byte) (uint64, int, error) {
	var value uint64
	for i := 0; i < 10; i++ {
		if i >= len(data) {
			return 0, 0, fmt.Errorf("%w: truncated varint", ErrProtocol)
		}
		b := data[i]
		shift := uint(i * 7)
		if shift == 63 && b > 1 {
			return 0, 0, fmt.Errorf("%w: varint overflow", ErrProtocol)
		}
		value |= uint64(b&127) << shift
		if b < 128 {
			return value, i + 1, nil
		}
	}
	return 0, 0, fmt.Errorf("%w: invalid varint", ErrProtocol)
}

// AppendFieldBytes appends a length-delimited (wire type 2) protobuf field to dst.
func AppendFieldBytes(dst []byte, number uint64, value []byte) []byte {
	dst = append(dst, EncodeVarint((number<<3)|2)...)
	dst = append(dst, EncodeVarint(uint64(len(value)))...)
	return append(dst, value...)
}

// AppendFieldString appends a UTF-8 string (wire type 2) protobuf field to dst.
func AppendFieldString(dst []byte, number uint64, value string) []byte {
	return AppendFieldBytes(dst, number, []byte(value))
}

// AppendFieldVarint appends a varint (wire type 0) protobuf field to dst.
func AppendFieldVarint(dst []byte, number uint64, value uint64) []byte {
	dst = append(dst, EncodeVarint(number<<3)...)
	return append(dst, EncodeVarint(value)...)
}

// WireValue holds a single decoded protobuf wire field entry.
type WireValue struct {
	WireType uint8
	Varint   uint64
	Bytes    []byte
}

// WireFields maps protobuf field numbers to their decoded wire values in order of appearance.
type WireFields map[uint64][]WireValue

// One returns the unique value for field number if present.
func (wf WireFields) One(number uint64) (WireValue, bool, error) {
	vals := wf[number]
	if len(vals) > 1 {
		return WireValue{}, false, fmt.Errorf("%w: duplicate field %d", ErrProtocol, number)
	}
	if len(vals) == 0 {
		return WireValue{}, false, nil
	}
	return vals[0], true, nil
}

// OneVarint returns the unique varint value for field number, or def when absent.
func (wf WireFields) OneVarint(number uint64, def uint64) (uint64, error) {
	val, ok, err := wf.One(number)
	if err != nil {
		return 0, err
	}
	if !ok {
		return def, nil
	}
	if val.WireType != 0 {
		return 0, fmt.Errorf("%w: field %d is not a varint", ErrProtocol, number)
	}
	return val.Varint, nil
}

// OneBytes returns the unique byte slice for field number, or def when absent.
func (wf WireFields) OneBytes(number uint64, def []byte) ([]byte, error) {
	val, ok, err := wf.One(number)
	if err != nil {
		return nil, err
	}
	if !ok {
		return def, nil
	}
	if val.WireType != 2 && val.WireType != 1 && val.WireType != 5 {
		return nil, fmt.Errorf("%w: field %d is not bytes", ErrProtocol, number)
	}
	return val.Bytes, nil
}

// ParseWireFields decodes a compact protobuf wire payload matching Muse's framing rules.
func ParseWireFields(data []byte) (WireFields, error) {
	if len(data) > MaxBodyBytes {
		return nil, fmt.Errorf("%w: invalid frame size", ErrProtocol)
	}
	result := make(WireFields)
	offset := 0
	for offset < len(data) {
		tag, n, err := DecodeVarint(data[offset:])
		if err != nil {
			return nil, err
		}
		offset += n
		number := tag >> 3
		wireType := uint8(tag & 7)
		if number == 0 {
			return nil, fmt.Errorf("%w: invalid field number 0", ErrProtocol)
		}

		var wv WireValue
		wv.WireType = wireType
		switch wireType {
		case 0:
			v, vn, err := DecodeVarint(data[offset:])
			if err != nil {
				return nil, err
			}
			offset += vn
			wv.Varint = v
		case 1:
			if len(data)-offset < 8 {
				return nil, fmt.Errorf("%w: truncated fixed64 field", ErrProtocol)
			}
			wv.Bytes = data[offset : offset+8]
			offset += 8
		case 2:
			size, sn, err := DecodeVarint(data[offset:])
			if err != nil {
				return nil, err
			}
			offset += sn
			if size > uint64(len(data)-offset) {
				return nil, fmt.Errorf("%w: truncated length-delimited field", ErrProtocol)
			}
			wv.Bytes = data[offset : offset+int(size)]
			offset += int(size)
		case 5:
			if len(data)-offset < 4 {
				return nil, fmt.Errorf("%w: truncated fixed32 field", ErrProtocol)
			}
			wv.Bytes = data[offset : offset+4]
			offset += 4
		default:
			return nil, fmt.Errorf("%w: unsupported wire type %d", ErrProtocol, wireType)
		}
		result[number] = append(result[number], wv)
	}
	return result, nil
}

// HKDF2 computes two 32-byte outputs (nextCK, key) from chainingKey and ikm using HMAC-SHA256,
// matching Muse's Noise HKDF construction.
func HKDF2(chainingKey, ikm []byte) ([]byte, []byte) {
	tempMac := hmac.New(sha256.New, chainingKey)
	tempMac.Write(ikm)
	prk := tempMac.Sum(nil)

	m1 := hmac.New(sha256.New, prk)
	m1.Write([]byte{0x01})
	first := m1.Sum(nil)

	m2 := hmac.New(sha256.New, prk)
	m2.Write(first)
	m2.Write([]byte{0x02})
	second := m2.Sum(nil)
	return first, second
}

// CipherState manages AES-256-GCM encryption/decryption with a 12-byte big-endian counter nonce.
type CipherState struct {
	aead  cipher.AEAD
	nonce uint64
	dead  bool
}

// NewCipherState constructs a CipherState. When key is empty, the state passes plaintext through unencrypted.
func NewCipherState(key []byte) (*CipherState, error) {
	if len(key) == 0 {
		return &CipherState{}, nil
	}
	if len(key) != 32 {
		return nil, fmt.Errorf("%w: invalid AES-256 key length %d", ErrProtocol, len(key))
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, fmt.Errorf("%w: create aes cipher: %v", ErrProtocol, err)
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, fmt.Errorf("%w: create gcm: %v", ErrProtocol, err)
	}
	return &CipherState{aead: aead}, nil
}

// HasKey reports whether this CipherState has an initialized AES-256-GCM key.
func (c *CipherState) HasKey() bool {
	return c != nil && c.aead != nil
}

// Nonce returns the next 64-bit nonce counter value.
func (c *CipherState) Nonce() uint64 {
	if c == nil {
		return 0
	}
	return c.nonce
}

// EncryptWithAD encrypts plaintext with associated data ad using a 12-byte big-endian nonce.
func (c *CipherState) EncryptWithAD(ad, plaintext []byte) ([]byte, error) {
	if c == nil || c.dead || c.nonce >= MaxNonce {
		return nil, fmt.Errorf("%w: cipher unavailable", ErrProtocol)
	}
	if c.aead == nil {
		out := make([]byte, len(plaintext))
		copy(out, plaintext)
		return out, nil
	}
	var nonce [12]byte
	binary.BigEndian.PutUint64(nonce[4:], c.nonce)
	c.nonce++
	return c.aead.Seal(nil, nonce[:], plaintext, ad), nil
}

// DecryptWithAD authenticates and decrypts ciphertext with associated data ad using a 12-byte big-endian nonce.
func (c *CipherState) DecryptWithAD(ad, ciphertext []byte) ([]byte, error) {
	if c == nil || c.dead || c.nonce >= MaxNonce {
		return nil, fmt.Errorf("%w: cipher unavailable", ErrProtocol)
	}
	if c.aead == nil {
		out := make([]byte, len(ciphertext))
		copy(out, ciphertext)
		return out, nil
	}
	var nonce [12]byte
	binary.BigEndian.PutUint64(nonce[4:], c.nonce)
	c.nonce++
	pt, err := c.aead.Open(nil, nonce[:], ciphertext, ad)
	if err != nil {
		c.dead = true
		return nil, fmt.Errorf("%w: cipher authentication failed", ErrProtocol)
	}
	return pt, nil
}

// SymmetricState tracks the Noise protocol chaining key, handshake hash, and active CipherState.
type SymmetricState struct {
	hash        [32]byte
	chainingKey [32]byte
	cipher      *CipherState
}

// NewSymmetricState initializes a SymmetricState with protocolName (zero-padded to 32 bytes if <= 32 bytes)
// and mixes in prologue via MixHash(prologue).
func NewSymmetricState(protocolName string, prologue []byte) *SymmetricState {
	var h [32]byte
	if len(protocolName) <= 32 {
		copy(h[:], protocolName)
	} else {
		h = sha256.Sum256([]byte(protocolName))
	}
	ss := &SymmetricState{
		hash:        h,
		chainingKey: h,
		cipher:      &CipherState{},
	}
	ss.MixHash(prologue)
	return ss
}

// Hash returns a copy of the current 32-byte handshake hash h.
func (ss *SymmetricState) Hash() []byte {
	out := make([]byte, 32)
	copy(out, ss.hash[:])
	return out
}

// ChainingKey returns a copy of the current 32-byte chaining key ck.
func (ss *SymmetricState) ChainingKey() []byte {
	out := make([]byte, 32)
	copy(out, ss.chainingKey[:])
	return out
}

// MixHash sets h = SHA256(h || data).
func (ss *SymmetricState) MixHash(data []byte) {
	hasher := sha256.New()
	hasher.Write(ss.hash[:])
	hasher.Write(data)
	copy(ss.hash[:], hasher.Sum(nil))
}

// MixKey derives (nextCK, k) = HKDF2(ck, ikm) and initializes a fresh CipherState with k.
func (ss *SymmetricState) MixKey(ikm []byte) error {
	nextCK, k := HKDF2(ss.chainingKey[:], ikm)
	copy(ss.chainingKey[:], nextCK)
	c, err := NewCipherState(k)
	if err != nil {
		return err
	}
	ss.cipher = c
	return nil
}

// EncryptAndHash encrypts plaintext with the current hash as AD and mixes the ciphertext into h.
func (ss *SymmetricState) EncryptAndHash(plaintext []byte) ([]byte, error) {
	ct, err := ss.cipher.EncryptWithAD(ss.hash[:], plaintext)
	if err != nil {
		return nil, err
	}
	ss.MixHash(ct)
	return ct, nil
}

// DecryptAndHash decrypts ciphertext with the current hash as AD and mixes the ciphertext into h.
func (ss *SymmetricState) DecryptAndHash(ciphertext []byte) ([]byte, error) {
	pt, err := ss.cipher.DecryptWithAD(ss.hash[:], ciphertext)
	if err != nil {
		return nil, err
	}
	ss.MixHash(ciphertext)
	return pt, nil
}

// Split derives the two transport CipherStates (c1, c2) = HKDF2(ck, nil).
func (ss *SymmetricState) Split() (*CipherState, *CipherState, error) {
	k1, k2 := HKDF2(ss.chainingKey[:], nil)
	c1, err := NewCipherState(k1)
	if err != nil {
		return nil, nil, err
	}
	c2, err := NewCipherState(k2)
	if err != nil {
		return nil, nil, err
	}
	return c1, c2, nil
}

// HandshakeState implements the Noise_XX_25519_AESGCM_SHA256 initiator and responder state machines.
type HandshakeState struct {
	ss          *SymmetricState
	initiator   bool
	phase       int // 0: msg1, 1: msg2, 2: msg3, 3: completed
	e           *ecdh.PrivateKey
	s           *ecdh.PrivateKey
	re          *ecdh.PublicKey
	rs          *ecdh.PublicKey
	checkAttest bool
}

// NewHandshakeState constructs a Noise XX HandshakeState for either initiator or responder.
// If staticKey is nil, a fresh X25519 static keypair is generated automatically.
func NewHandshakeState(initiator bool, staticKey *ecdh.PrivateKey) (*HandshakeState, error) {
	var err error
	if staticKey == nil {
		staticKey, err = ecdh.X25519().GenerateKey(rand.Reader)
		if err != nil {
			return nil, fmt.Errorf("%w: generate static key: %v", ErrProtocol, err)
		}
	}
	return &HandshakeState{
		ss:          NewSymmetricState(NoiseProtocolName, nil),
		initiator:   initiator,
		s:           staticKey,
		checkAttest: true,
	}, nil
}

// NewMuseHandshake constructs an initiator HandshakeState matching Muse's client NoiseXX defaults.
func NewMuseHandshake() (*HandshakeState, error) {
	return NewHandshakeState(true, nil)
}

// WriteMessage advances the Noise XX handshake by producing the next outbound handshake message.
// On the final initiator message (phase 2 -> 3), it returns non-nil (sendCipher, recvCipher).
func (hs *HandshakeState) WriteMessage(payload []byte) (msg []byte, sendCipher, recvCipher *CipherState, err error) {
	switch {
	case hs.initiator && hs.phase == 0:
		// -> e
		hs.e, err = ecdh.X25519().GenerateKey(rand.Reader)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: generate ephemeral key: %v", ErrProtocol, err)
		}
		pub := hs.e.PublicKey().Bytes()
		hs.ss.MixHash(pub)
		encPayload, err := hs.ss.EncryptAndHash(payload)
		if err != nil {
			return nil, nil, nil, err
		}
		hs.phase = 1
		out := make([]byte, 0, len(pub)+len(encPayload))
		out = append(out, pub...)
		out = append(out, encPayload...)
		return out, nil, nil, nil

	case !hs.initiator && hs.phase == 1:
		// <- e, ee, s, es
		if hs.re == nil {
			return nil, nil, nil, fmt.Errorf("%w: missing remote ephemeral key", ErrProtocol)
		}
		hs.e, err = ecdh.X25519().GenerateKey(rand.Reader)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: generate ephemeral key: %v", ErrProtocol, err)
		}
		pub := hs.e.PublicKey().Bytes()
		hs.ss.MixHash(pub)

		eeSecret, err := hs.e.ECDH(hs.re)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: ee dh failed: %v", ErrProtocol, err)
		}
		if err := hs.ss.MixKey(eeSecret); err != nil {
			return nil, nil, nil, err
		}

		encStatic, err := hs.ss.EncryptAndHash(hs.s.PublicKey().Bytes())
		if err != nil {
			return nil, nil, nil, err
		}

		esSecret, err := hs.s.ECDH(hs.re)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: es dh failed: %v", ErrProtocol, err)
		}
		if err := hs.ss.MixKey(esSecret); err != nil {
			return nil, nil, nil, err
		}

		encPayload, err := hs.ss.EncryptAndHash(payload)
		if err != nil {
			return nil, nil, nil, err
		}
		hs.phase = 2
		out := make([]byte, 0, len(pub)+len(encStatic)+len(encPayload))
		out = append(out, pub...)
		out = append(out, encStatic...)
		out = append(out, encPayload...)
		return out, nil, nil, nil

	case hs.initiator && hs.phase == 2:
		// -> s, se
		if hs.re == nil {
			return nil, nil, nil, fmt.Errorf("%w: missing remote ephemeral key", ErrProtocol)
		}
		encStatic, err := hs.ss.EncryptAndHash(hs.s.PublicKey().Bytes())
		if err != nil {
			return nil, nil, nil, err
		}
		seSecret, err := hs.s.ECDH(hs.re)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: se dh failed: %v", ErrProtocol, err)
		}
		if err := hs.ss.MixKey(seSecret); err != nil {
			return nil, nil, nil, err
		}
		encPayload, err := hs.ss.EncryptAndHash(payload)
		if err != nil {
			return nil, nil, nil, err
		}
		c1, c2, err := hs.ss.Split()
		if err != nil {
			return nil, nil, nil, err
		}
		hs.phase = 3
		hs.e = nil
		out := make([]byte, 0, len(encStatic)+len(encPayload))
		out = append(out, encStatic...)
		out = append(out, encPayload...)
		return out, c1, c2, nil

	default:
		return nil, nil, nil, fmt.Errorf("%w: invalid handshake write phase %d", ErrProtocol, hs.phase)
	}
}

// ReadMessage processes an inbound handshake message and advances the Noise XX state machine.
// On the final responder message (phase 2 -> 3), it returns non-nil (sendCipher, recvCipher).
func (hs *HandshakeState) ReadMessage(msg []byte) (payload []byte, sendCipher, recvCipher *CipherState, err error) {
	switch {
	case !hs.initiator && hs.phase == 0:
		// -> e
		if len(msg) < 32 || len(msg) > MaxWSFrameBytes {
			return nil, nil, nil, fmt.Errorf("%w: invalid handshake message 1 length", ErrProtocol)
		}
		hs.re, err = ecdh.X25519().NewPublicKey(msg[:32])
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: invalid remote ephemeral key", ErrProtocol)
		}
		hs.ss.MixHash(msg[:32])
		payload, err = hs.ss.DecryptAndHash(msg[32:])
		if err != nil {
			return nil, nil, nil, err
		}
		hs.phase = 1
		return payload, nil, nil, nil

	case hs.initiator && hs.phase == 1:
		// <- e, ee, s, es
		if len(msg) < 96 || len(msg) > MaxWSFrameBytes {
			return nil, nil, nil, fmt.Errorf("%w: invalid handshake response length", ErrProtocol)
		}
		hs.re, err = ecdh.X25519().NewPublicKey(msg[:32])
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: invalid remote ephemeral key", ErrProtocol)
		}
		hs.ss.MixHash(msg[:32])

		eeSecret, err := hs.e.ECDH(hs.re)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: ee dh failed: %v", ErrProtocol, err)
		}
		if err := hs.ss.MixKey(eeSecret); err != nil {
			return nil, nil, nil, err
		}

		rsBytes, err := hs.ss.DecryptAndHash(msg[32:80])
		if err != nil {
			return nil, nil, nil, err
		}
		hs.rs, err = ecdh.X25519().NewPublicKey(rsBytes)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: invalid remote static key", ErrProtocol)
		}

		esSecret, err := hs.e.ECDH(hs.rs)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: es dh failed: %v", ErrProtocol, err)
		}
		if err := hs.ss.MixKey(esSecret); err != nil {
			return nil, nil, nil, err
		}

		payload, err = hs.ss.DecryptAndHash(msg[80:])
		if err != nil {
			return nil, nil, nil, err
		}
		if hs.checkAttest {
			if err := validateAttestation(payload); err != nil {
				return nil, nil, nil, err
			}
		}
		hs.phase = 2
		return payload, nil, nil, nil

	case !hs.initiator && hs.phase == 2:
		// -> s, se
		if len(msg) < 48 || len(msg) > MaxWSFrameBytes {
			return nil, nil, nil, fmt.Errorf("%w: invalid handshake message 3 length", ErrProtocol)
		}
		rsBytes, err := hs.ss.DecryptAndHash(msg[:48])
		if err != nil {
			return nil, nil, nil, err
		}
		hs.rs, err = ecdh.X25519().NewPublicKey(rsBytes)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: invalid remote static key", ErrProtocol)
		}
		seSecret, err := hs.e.ECDH(hs.rs)
		if err != nil {
			return nil, nil, nil, fmt.Errorf("%w: se dh failed: %v", ErrProtocol, err)
		}
		if err := hs.ss.MixKey(seSecret); err != nil {
			return nil, nil, nil, err
		}
		payload, err = hs.ss.DecryptAndHash(msg[48:])
		if err != nil {
			return nil, nil, nil, err
		}
		c1, c2, err := hs.ss.Split()
		if err != nil {
			return nil, nil, nil, err
		}
		hs.phase = 3
		hs.e = nil
		// Responder receives with c1 (initiator's send) and sends with c2 (initiator's recv).
		return payload, c2, c1, nil

	default:
		return nil, nil, nil, fmt.Errorf("%w: invalid handshake read phase %d", ErrProtocol, hs.phase)
	}
}

// MuseFirstMessage generates the Muse initiator's first handshake message containing a 32-byte random nonce field.
func (hs *HandshakeState) MuseFirstMessage() ([]byte, error) {
	nonce := make([]byte, 32)
	if _, err := io.ReadFull(rand.Reader, nonce); err != nil {
		return nil, fmt.Errorf("%w: read random nonce: %v", ErrProtocol, err)
	}
	payload := AppendFieldBytes(nil, 1, nonce)
	msg, _, _, err := hs.WriteMessage(payload)
	return msg, err
}

// MuseFinishHandshake processes the responder's second handshake message and returns the third message
// along with the initialized (send, recv) transport CipherStates.
func (hs *HandshakeState) MuseFinishHandshake(msg2 []byte) ([]byte, *CipherState, *CipherState, error) {
	if _, _, _, err := hs.ReadMessage(msg2); err != nil {
		hs.e = nil
		return nil, nil, nil, err
	}
	return hs.WriteMessage(nil)
}

func validateAttestation(attestation []byte) error {
	fields, err := ParseWireFields(attestation)
	if err != nil {
		return nil
	}
	if _, hasField5 := fields[5]; hasField5 {
		return ErrConfidentialVM
	}
	if v, err := fields.OneVarint(2, 0); err == nil && (v == 1 || v == 2) {
		return ErrConfidentialVM
	}
	return nil
}

type pendingFrame struct {
	createdAt time.Time
	total     int
	chunks    map[int][]byte
}

// FrameDecoder reassembles chunked Noise transport frames into bounded payloads.
type FrameDecoder struct {
	pending map[uint64]*pendingFrame
}

// NewFrameDecoder constructs an empty FrameDecoder.
func NewFrameDecoder() *FrameDecoder {
	return &FrameDecoder{
		pending: make(map[uint64]*pendingFrame),
	}
}

// Feed decodes one decrypted transport frame chunk and returns the reassembled message when complete.
func (fd *FrameDecoder) Feed(data []byte) ([]byte, error) {
	fields, err := ParseWireFields(data)
	if err != nil {
		return nil, err
	}
	identity, err := fields.OneVarint(1, 0)
	if err != nil {
		return nil, err
	}
	index64, err := fields.OneVarint(2, 0)
	if err != nil {
		return nil, err
	}
	total64, err := fields.OneVarint(3, 1)
	if err != nil {
		return nil, err
	}
	payload, err := fields.OneBytes(4, nil)
	if err != nil {
		return nil, err
	}

	if total64 < 1 || total64 > maxChunkCount || index64 >= total64 {
		return nil, fmt.Errorf("%w: invalid chunk index", ErrProtocol)
	}
	if len(payload) > MaxChunkPayloadBytes {
		return nil, fmt.Errorf("%w: invalid chunk size", ErrProtocol)
	}

	total := int(total64)
	index := int(index64)
	now := time.Now()
	for id, item := range fd.pending {
		if now.Sub(item.createdAt) >= partialFrameTimeout {
			delete(fd.pending, id)
		}
	}

	item, exists := fd.pending[identity]
	if !exists {
		if len(fd.pending) >= maxPendingFrames {
			return nil, fmt.Errorf("%w: too many partial frames", ErrProtocol)
		}
		item = &pendingFrame{
			createdAt: now,
			total:     total,
			chunks:    make(map[int][]byte, total),
		}
		fd.pending[identity] = item
	}
	if item.total != total {
		return nil, fmt.Errorf("%w: inconsistent chunk total", ErrProtocol)
	}
	if _, dup := item.chunks[index]; dup {
		return nil, fmt.Errorf("%w: duplicate chunk index", ErrProtocol)
	}

	chunkCopy := make([]byte, len(payload))
	copy(chunkCopy, payload)
	item.chunks[index] = chunkCopy

	totalBuffered := 0
	for _, p := range fd.pending {
		for _, c := range p.chunks {
			totalBuffered += len(c)
		}
	}
	if totalBuffered > MaxBodyBytes {
		return nil, fmt.Errorf("%w: frame too large", ErrProtocol)
	}

	if len(item.chunks) < total {
		return nil, nil
	}

	delete(fd.pending, identity)
	assembled := make([]byte, 0, totalBuffered)
	for i := 0; i < total; i++ {
		assembled = append(assembled, item.chunks[i]...)
	}
	return assembled, nil
}

// EncodeRequestFrames encodes an HTTP-over-Noise ServiceRequest into encrypted transport frames.
func EncodeRequestFrames(method, path string, body []byte, service uint64, cipher *CipherState) ([][]byte, error) {
	if cipher == nil {
		return nil, fmt.Errorf("%w: cipher is required", ErrProtocol)
	}
	var headers []byte
	for _, kv := range [][2]string{
		{"x-app-id", "hatch-web"},
		{"Content-Type", "application/json"},
		{"Accept-Language", "zh-CN"},
		{"Accept-Encoding", "identity"},
	} {
		hdr := AppendFieldString(nil, 1, kv[0])
		hdr = AppendFieldString(hdr, 2, kv[1])
		headers = AppendFieldBytes(headers, 3, hdr)
	}

	req := AppendFieldString(nil, 1, method)
	req = AppendFieldString(req, 2, path)
	req = append(req, headers...)
	req = AppendFieldBytes(req, 4, body)
	req = AppendFieldVarint(req, 5, 1)

	streamFrame := AppendFieldVarint(nil, 1, 1)
	streamFrame = AppendFieldBytes(streamFrame, 2, req)

	envelope := AppendFieldVarint(nil, 1, service)
	envelope = AppendFieldBytes(envelope, 2, streamFrame)
	if len(envelope) > MaxBodyBytes {
		return nil, fmt.Errorf("%w: request too large", ErrProtocol)
	}

	var idBytes [8]byte
	if _, err := io.ReadFull(rand.Reader, idBytes[:]); err != nil {
		return nil, fmt.Errorf("%w: generate frame id: %v", ErrProtocol, err)
	}
	identity := binary.BigEndian.Uint64(idBytes[:])

	total := (len(envelope) + MaxChunkPayloadBytes - 1) / MaxChunkPayloadBytes
	if total < 1 {
		total = 1
	}
	frames := make([][]byte, 0, total)
	for i := 0; i < total; i++ {
		start := i * MaxChunkPayloadBytes
		end := start + MaxChunkPayloadBytes
		if end > len(envelope) {
			end = len(envelope)
		}
		chunk := AppendFieldVarint(nil, 1, identity)
		chunk = AppendFieldVarint(chunk, 2, uint64(i))
		chunk = AppendFieldVarint(chunk, 3, uint64(total))
		chunk = AppendFieldBytes(chunk, 4, envelope[start:end])

		encrypted, err := cipher.EncryptWithAD(nil, chunk)
		if err != nil {
			return nil, err
		}
		frames = append(frames, encrypted)
	}
	return frames, nil
}
