package muse

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/binary"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	_ "modernc.org/sqlite"
)

func openTestEnv(t *testing.T) (*store.Store, *hubcrypto.KeyRing, *realtime.Broker, *Service, string) {
	t.Helper()
	dir := t.TempDir()
	st, err := store.Open(dir)
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() {
		_ = st.Close()
	})
	kr, err := hubcrypto.LoadOrCreateKeyRing(filepath.Join(dir, "hub_aead.key"))
	if err != nil {
		t.Fatalf("LoadOrCreateKeyRing: %v", err)
	}
	broker := realtime.NewBroker()
	svc := NewService(st, kr, broker)
	svc.SetAllowPrivateForTest(true)
	return st, kr, broker, svc, dir
}

func TestProtobufVarintAndWireFields(t *testing.T) {
	cases := []uint64{0, 1, 127, 128, 300, 16384, (1 << 32) - 1, math.MaxUint64}
	for _, want := range cases {
		enc := EncodeVarint(want)
		got, n, err := DecodeVarint(enc)
		if err != nil {
			t.Fatalf("DecodeVarint(%d): %v", want, err)
		}
		if got != want || n != len(enc) {
			t.Fatalf("varint mismatch for %d: got=%d n=%d len=%d", want, got, n, len(enc))
		}
	}

	var payload []byte
	payload = AppendFieldVarint(payload, 1, 123)
	payload = AppendFieldString(payload, 2, "hello")
	payload = AppendFieldBytes(payload, 3, []byte{0x01, 0x02, 0x03})

	fields, err := ParseWireFields(payload)
	if err != nil {
		t.Fatalf("ParseWireFields: %v", err)
	}
	v1, err := fields.OneVarint(1, 0)
	if err != nil || v1 != 123 {
		t.Fatalf("field 1 mismatch: v=%d err=%v", v1, err)
	}
	v2, err := fields.OneBytes(2, nil)
	if err != nil || string(v2) != "hello" {
		t.Fatalf("field 2 mismatch: v=%q err=%v", v2, err)
	}
	v3, err := fields.OneBytes(3, nil)
	if err != nil || !bytes.Equal(v3, []byte{0x01, 0x02, 0x03}) {
		t.Fatalf("field 3 mismatch: v=%x err=%v", v3, err)
	}

	// Duplicate field rejected by One
	dupPayload := append(AppendFieldVarint(nil, 1, 1), AppendFieldVarint(nil, 1, 2)...)
	dupFields, err := ParseWireFields(dupPayload)
	if err != nil {
		t.Fatalf("ParseWireFields(dup): %v", err)
	}
	if _, _, err := dupFields.One(1); !errors.Is(err, ErrProtocol) {
		t.Fatalf("expected ErrProtocol on duplicate One(), got %v", err)
	}

	// Corrupt payloads matching test_muse_native.py
	badPayloads := [][]byte{
		{0x80},
		{0x12, 0x05, 'x'},
		{0x00},
		bytes.Repeat([]byte{0xff}, 12),
	}
	for i, bad := range badPayloads {
		if _, err := ParseWireFields(bad); !errors.Is(err, ErrProtocol) {
			t.Fatalf("bad[%d]: expected ErrProtocol, got %v", i, err)
		}
	}

	// FrameDecoder out-of-order reassembly and chunk limit enforcement
	fd := NewFrameDecoder()
	f1 := AppendFieldVarint(nil, 1, 5)
	f1 = AppendFieldVarint(f1, 2, 1)
	f1 = AppendFieldVarint(f1, 3, 2)
	f1 = AppendFieldBytes(f1, 4, []byte("world"))
	if out, err := fd.Feed(f1); err != nil || out != nil {
		t.Fatalf("expected nil incomplete frame, got out=%q err=%v", out, err)
	}
	f0 := AppendFieldVarint(nil, 1, 5)
	f0 = AppendFieldVarint(f0, 2, 0)
	f0 = AppendFieldVarint(f0, 3, 2)
	f0 = AppendFieldBytes(f0, 4, []byte("hello "))
	out, err := fd.Feed(f0)
	if err != nil || string(out) != "hello world" {
		t.Fatalf("expected 'hello world', got %q err=%v", out, err)
	}
	if _, err := fd.Feed(AppendFieldVarint(nil, 3, 300)); !errors.Is(err, ErrProtocol) {
		t.Fatalf("expected ErrProtocol for total > 256, got %v", err)
	}
}

func TestNoiseXXHandshakeAndCipherStateCompatibility(t *testing.T) {
	// Verify SymmetricState initial hash & prologue match protocol.py:
	// h = SHA256(b"Noise_XX_25519_AESGCM_SHA256".ljust(32, b"\0") + b"")
	var padded [32]byte
	copy(padded[:], NoiseProtocolName)
	wantInitHash := sha256.Sum256(padded[:])
	ss := NewSymmetricState(NoiseProtocolName, nil)
	if !bytes.Equal(ss.Hash(), wantInitHash[:]) {
		t.Fatalf("initial hash mismatch: got %x want %x", ss.Hash(), wantInitHash)
	}

	// Verify CipherState uses 12-byte big-endian nonce and AD
	key := bytes.Repeat([]byte{0x42}, 32)
	cs, err := NewCipherState(key)
	if err != nil {
		t.Fatalf("NewCipherState: %v", err)
	}
	ad := []byte("associated-data")
	ct0, err := cs.EncryptWithAD(ad, []byte("msg0"))
	if err != nil {
		t.Fatalf("EncryptWithAD(0): %v", err)
	}
	ct1, err := cs.EncryptWithAD(ad, []byte("msg1"))
	if err != nil {
		t.Fatalf("EncryptWithAD(1): %v", err)
	}

	block, _ := aes.NewCipher(key)
	gcm, _ := cipher.NewGCM(block)
	var nonce0, nonce1 [12]byte
	binary.BigEndian.PutUint64(nonce0[4:], 0)
	binary.BigEndian.PutUint64(nonce1[4:], 1)

	pt0, err := gcm.Open(nil, nonce0[:], ct0, ad)
	if err != nil || string(pt0) != "msg0" {
		t.Fatalf("big-endian nonce 0 mismatch: pt=%q err=%v", pt0, err)
	}
	pt1, err := gcm.Open(nil, nonce1[:], ct1, ad)
	if err != nil || string(pt1) != "msg1" {
		t.Fatalf("big-endian nonce 1 mismatch: pt=%q err=%v", pt1, err)
	}

	// Full Noise XX initiator <-> responder handshake roundtrip
	initHS, err := NewMuseHandshake()
	if err != nil {
		t.Fatalf("NewMuseHandshake: %v", err)
	}
	respStatic, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		t.Fatalf("GenerateKey: %v", err)
	}
	respHS, err := NewHandshakeState(false, respStatic)
	if err != nil {
		t.Fatalf("NewHandshakeState(responder): %v", err)
	}

	msg1, err := initHS.MuseFirstMessage()
	if err != nil {
		t.Fatalf("MuseFirstMessage: %v", err)
	}
	p1, _, _, err := respHS.ReadMessage(msg1)
	if err != nil {
		t.Fatalf("responder ReadMessage(msg1): %v", err)
	}
	p1Fields, err := ParseWireFields(p1)
	if err != nil {
		t.Fatalf("ParseWireFields(msg1 payload): %v", err)
	}
	if nonceBytes, err := p1Fields.OneBytes(1, nil); err != nil || len(nonceBytes) != 32 {
		t.Fatalf("expected 32-byte random nonce in msg1, got len=%d err=%v", len(nonceBytes), err)
	}

	msg2, _, _, err := respHS.WriteMessage([]byte("standard VM attestation"))
	if err != nil {
		t.Fatalf("responder WriteMessage(msg2): %v", err)
	}
	msg3, initSend, initRecv, err := initHS.MuseFinishHandshake(msg2)
	if err != nil {
		t.Fatalf("MuseFinishHandshake(msg2): %v", err)
	}
	p3, respSend, respRecv, err := respHS.ReadMessage(msg3)
	if err != nil {
		t.Fatalf("responder ReadMessage(msg3): %v", err)
	}
	if len(p3) != 0 {
		t.Fatalf("expected empty msg3 payload, got %x", p3)
	}

	// Bidirectional encrypted transport roundtrip
	for i := 0; i < 5; i++ {
		reqText := []byte("hello from initiator")
		ctReq, err := initSend.EncryptWithAD(nil, reqText)
		if err != nil {
			t.Fatalf("initSend: %v", err)
		}
		ptReq, err := respRecv.DecryptWithAD(nil, ctReq)
		if err != nil || !bytes.Equal(ptReq, reqText) {
			t.Fatalf("respRecv mismatch: pt=%q err=%v", ptReq, err)
		}

		respText := []byte("hello from responder")
		ctResp, err := respSend.EncryptWithAD(nil, respText)
		if err != nil {
			t.Fatalf("respSend: %v", err)
		}
		ptResp, err := initRecv.DecryptWithAD(nil, ctResp)
		if err != nil || !bytes.Equal(ptResp, respText) {
			t.Fatalf("initRecv mismatch: pt=%q err=%v", ptResp, err)
		}
	}

	// Tampered ciphertext poisons cipher state
	damaged, _ := initSend.EncryptWithAD(nil, []byte("secret"))
	damaged[len(damaged)-1] ^= 0xff
	if _, err := respRecv.DecryptWithAD(nil, damaged); !errors.Is(err, ErrProtocol) {
		t.Fatalf("expected ErrProtocol on damaged ciphertext, got %v", err)
	}
	// Subsequent decrypt on poisoned cipher must fail even with valid ciphertext
	validNext, _ := initSend.EncryptWithAD(nil, []byte("after"))
	if _, err := respRecv.DecryptWithAD(nil, validNext); !errors.Is(err, ErrProtocol) {
		t.Fatalf("expected poisoned cipher error, got %v", err)
	}

	// Confidential VM recovery-key challenge must be rejected
	initHS2, _ := NewMuseHandshake()
	respHS2, _ := NewHandshakeState(false, nil)
	m1, _ := initHS2.MuseFirstMessage()
	if _, _, _, err := respHS2.ReadMessage(m1); err != nil {
		t.Fatalf("ReadMessage(m1): %v", err)
	}
	challenge := AppendFieldString(nil, 1, "attestation")
	challenge = AppendFieldVarint(challenge, 2, 2)
	challenge = AppendFieldBytes(challenge, 3, bytes.Repeat([]byte{'x'}, 32))
	m2, _, _, err := respHS2.WriteMessage(challenge)
	if err != nil {
		t.Fatalf("WriteMessage(challenge): %v", err)
	}
	if _, _, _, err := initHS2.MuseFinishHandshake(m2); !errors.Is(err, ErrConfidentialVM) {
		t.Fatalf("expected ErrConfidentialVM, got %v", err)
	}
}

func TestServiceMultiAccountCRUDAndEncryptedCookies(t *testing.T) {
	st, kr, _, svc, dir := openTestEnv(t)
	ctx := context.Background()

	// Reject header-injection / empty cookies
	if _, err := svc.AddOrUpdateAccount(ctx, "bad", "muse", "hatch_sess=abc\r\nInjected: 1", AccountConfig{}); !errors.Is(err, ErrInvalidCookie) {
		t.Fatalf("expected ErrInvalidCookie on CRLF, got %v", err)
	}
	if _, err := svc.AddOrUpdateAccount(ctx, "bad-url", "muse", "hatch_sess=abc", AccountConfig{BaseURL: "ftp://example.com"}); !errors.Is(err, ErrInvalidConfig) {
		t.Fatalf("expected ErrInvalidConfig on ftp scheme, got %v", err)
	}

	secret1 := "hatch_sess=TOPSECRET_COOKIE_ONE"
	acc1, err := svc.AddOrUpdateAccount(ctx, "muse-primary", "muse", secret1, AccountConfig{
		AutoApprove: true,
		BaseURL:     "http://127.0.0.1:9001",
	})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount(acc1): %v", err)
	}
	acc2, err := svc.AddOrUpdateAccount(ctx, "muse-secondary", "muse", `{"cookies":[{"name":"hatch_sess","value":"TOPSECRET_COOKIE_TWO","domain":".muse.ai"}]}`, AccountConfig{})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount(acc2): %v", err)
	}
	if acc2.BaseURL != DefaultBaseURL {
		t.Fatalf("expected default BaseURL %q, got %q", DefaultBaseURL, acc2.BaseURL)
	}

	// Verify DTOs never expose cookies and DB row stores AEAD ciphertext
	list, err := svc.ListAccounts(ctx)
	if err != nil {
		t.Fatalf("ListAccounts: %v", err)
	}
	if len(list) != 2 {
		t.Fatalf("expected 2 accounts, got %d", len(list))
	}
	dtoBytes, _ := json.Marshal(list)
	if strings.Contains(string(dtoBytes), "TOPSECRET") {
		t.Fatalf("AccountDTO leaked cookie secret: %s", dtoBytes)
	}

	rec1, err := st.GetMuseAccount(ctx, acc1.ID)
	if err != nil {
		t.Fatalf("GetMuseAccount: %v", err)
	}
	if bytes.Contains(rec1.CredentialsEnc, []byte("TOPSECRET_COOKIE_ONE")) {
		t.Fatalf("expected encrypted credentials_enc, found plaintext secret")
	}
	pt, err := kr.Decrypt(rec1.CredentialsEnc, credentialsAAD)
	if err != nil {
		t.Fatalf("Decrypt credentials: %v", err)
	}
	if !strings.Contains(string(pt), "TOPSECRET_COOKIE_ONE") {
		t.Fatalf("decrypted payload mismatch: %s", pt)
	}

	// UpdateAccountConfig preserves BaseURL if omitted and updates status/AutoApprove
	if err := svc.UpdateAccountConfig(ctx, acc1.ID, AccountConfig{AutoApprove: false}, "paused"); err != nil {
		t.Fatalf("UpdateAccountConfig: %v", err)
	}
	listAfter, _ := svc.ListAccounts(ctx)
	for _, item := range listAfter {
		if item.ID == acc1.ID {
			if item.AutoApprove || item.Status != "paused" || item.BaseURL != "http://127.0.0.1:9001" {
				t.Fatalf("unexpected account state after update: %+v", item)
			}
		}
	}

	// Verify DB persists across direct SQLite inspection
	db, err := sql.Open("sqlite", filepath.Join(dir, "fleet.db"))
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	defer db.Close()
	var count int
	if err := db.QueryRow(`SELECT COUNT(*) FROM muse_accounts`).Scan(&count); err != nil || count != 2 {
		t.Fatalf("expected 2 rows in muse_accounts, got %d err=%v", count, err)
	}

	if err := svc.DeleteAccount(ctx, acc2.ID); err != nil {
		t.Fatalf("DeleteAccount: %v", err)
	}
	listFinal, _ := svc.ListAccounts(ctx)
	if len(listFinal) != 1 || listFinal[0].ID != acc1.ID {
		t.Fatalf("unexpected accounts after delete: %+v", listFinal)
	}
}

func TestServiceOperationsOverMockHTTP(t *testing.T) {
	_, _, _, svc, _ := openTestEnv(t)
	ctx := context.Background()

	var sendCalls atomic.Int32
	var stopCalls atomic.Int32
	var decideCalls atomic.Int32
	var largeScreenshot atomic.Bool

	validPNG := append([]byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'}, []byte("png-payload")...)

	mux := http.NewServeMux()
	mux.HandleFunc("/api/session/list", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Cookie") != "hatch_sess=mock-cookie" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok": true,
			"result": map[string]any{
				"sessions": []any{
					map[string]any{
						"session_id":     "sess-1",
						"title":          "Build Feature",
						"activity_state": "running",
						"activity_at":    "2026-12-07T09:00:00Z",
						"peer_sidechats": []any{
							map[string]any{"session_id": "side-1", "title": "Docs", "peer_id": "peer-a"},
						},
						"browser": map[string]any{
							"active": true,
							"status": "navigating",
							"url":    "https://example.org",
						},
					},
				},
			},
		})
	})
	mux.HandleFunc("/chat/stream", func(w http.ResponseWriter, r *http.Request) {
		sendCalls.Add(1)
		body, _ := io.ReadAll(r.Body)
		var req map[string]any
		_ = json.Unmarshal(body, &req)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"type":   "res",
			"status": "ok",
			"payload": map[string]any{
				"message_id": "msg-42",
				"echo":       req["message"],
			},
		})
	})
	mux.HandleFunc("/chat/cancel", func(w http.ResponseWriter, r *http.Request) {
		stopCalls.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
	})
	mux.HandleFunc("/approvals", func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"pending_approvals": []any{
				map[string]any{
					"approval_id":      "ap-1",
					"session_id":       "sess-1",
					"message_revision": 7,
					"status":           "pending",
					"tool_name":        "bash",
				},
			},
		})
	})
	mux.HandleFunc("/approvals/ap-1/decide", func(w http.ResponseWriter, r *http.Request) {
		decideCalls.Add(1)
		var req map[string]any
		_ = json.NewDecoder(r.Body).Decode(&req)
		if req["decision"] != "allow_once" || int64(req["expected_message_revision"].(float64)) != 7 {
			http.Error(w, "bad decision", http.StatusBadRequest)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
	})
	mux.HandleFunc("/api/browser/screenshot", func(w http.ResponseWriter, r *http.Request) {
		if largeScreenshot.Load() {
			w.Header().Set("Content-Type", "image/png")
			oversized := make([]byte, MaxBodyBytes+1)
			copy(oversized, validPNG)
			_, _ = w.Write(oversized)
			return
		}
		w.Header().Set("Content-Type", "image/png")
		_, _ = w.Write(validPNG)
	})

	ts := httptest.NewServer(mux)
	defer ts.Close()

	acc, err := svc.AddOrUpdateAccount(ctx, "mock-http", "muse", "hatch_sess=mock-cookie", AccountConfig{
		BaseURL: ts.URL,
	})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount: %v", err)
	}

	sessions, err := svc.ListSessions(ctx, acc.ID)
	if err != nil {
		t.Fatalf("ListSessions: %v", err)
	}
	if len(sessions) != 1 || sessions[0].SessionID != "sess-1" || len(sessions[0].SideChats) != 1 || sessions[0].Browser == nil || !sessions[0].Browser.Active {
		t.Fatalf("unexpected sessions: %+v", sessions)
	}

	// SendMessage idempotency by clientToken
	res1, err := svc.SendMessage(ctx, acc.ID, "sess-1", "hello muse", "tok-1")
	if err != nil {
		t.Fatalf("SendMessage(1): %v", err)
	}
	res2, err := svc.SendMessage(ctx, acc.ID, "sess-1", "hello muse", "tok-1")
	if err != nil {
		t.Fatalf("SendMessage(2): %v", err)
	}
	if sendCalls.Load() != 1 {
		t.Fatalf("expected exactly 1 upstream POST /chat/stream call, got %d", sendCalls.Load())
	}
	if res1["message_id"] != "msg-42" || res2["message_id"] != "msg-42" {
		t.Fatalf("unexpected SendMessage responses: res1=%v res2=%v", res1, res2)
	}
	if _, err := svc.SendMessage(ctx, acc.ID, "sess-1", "different text", "tok-1"); !errors.Is(err, ErrIdempotencyConflict) {
		t.Fatalf("expected ErrIdempotencyConflict, got %v", err)
	}

	if err := svc.StopSession(ctx, acc.ID, "sess-1"); err != nil {
		t.Fatalf("StopSession: %v", err)
	}
	if stopCalls.Load() != 1 {
		t.Fatalf("expected 1 StopSession call, got %d", stopCalls.Load())
	}

	approvals, err := svc.ListApprovals(ctx, acc.ID)
	if err != nil {
		t.Fatalf("ListApprovals: %v", err)
	}
	if len(approvals) != 1 || approvals[0].ApprovalID != "ap-1" || approvals[0].MessageRevision != 7 {
		t.Fatalf("unexpected approvals: %+v", approvals)
	}
	if err := svc.DecideApproval(ctx, acc.ID, "ap-1", true); err != nil {
		t.Fatalf("DecideApproval: %v", err)
	}
	if decideCalls.Load() != 1 {
		t.Fatalf("expected 1 DecideApproval call, got %d", decideCalls.Load())
	}

	// FetchScreenshot valid + >8 MiB rejection
	imgBytes, mimeType, err := svc.FetchScreenshot(ctx, acc.ID)
	if err != nil {
		t.Fatalf("FetchScreenshot(valid): %v", err)
	}
	if mimeType != "image/png" || !bytes.Equal(imgBytes, validPNG) {
		t.Fatalf("unexpected screenshot: mime=%q len=%d", mimeType, len(imgBytes))
	}

	largeScreenshot.Store(true)
	if _, _, err := svc.FetchScreenshot(ctx, acc.ID); !errors.Is(err, ErrResponseTooLarge) {
		t.Fatalf("expected ErrResponseTooLarge for >8 MiB screenshot, got %v", err)
	}
}

func TestServiceFullNoiseXXWebSocketMockGateway(t *testing.T) {
	_, _, _, svc, _ := openTestEnv(t)
	ctx := context.Background()

	var tsURL string
	mux := http.NewServeMux()
	mux.HandleFunc("/api/session", func(w http.ResponseWriter, r *http.Request) {
		wsURL := "ws" + strings.TrimPrefix(tsURL, "http") + "/v1/noise"
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status":       "assigned",
			"endpoint_url": wsURL,
			"vm_id":        "vm-noise-1",
			"vm_name":      "muse-vm",
		})
	})
	mux.HandleFunc("/api/hatch/token", func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"token": "hatch-jwt-token",
		})
	})
	mux.HandleFunc("/v1/noise", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("vm_id") != "vm-noise-1" || r.URL.Query().Get("auth_token") != "hatch-jwt-token" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true})
		if err != nil {
			return
		}
		defer conn.Close(websocket.StatusNormalClosure, "")

		hs, err := NewHandshakeState(false, nil)
		if err != nil {
			return
		}
		_, msg1, err := conn.Read(r.Context())
		if err != nil {
			return
		}
		if _, _, _, err := hs.ReadMessage(msg1); err != nil {
			return
		}
		msg2, _, _, err := hs.WriteMessage([]byte("standard VM attestation"))
		if err != nil {
			return
		}
		if err := conn.Write(r.Context(), websocket.MessageBinary, msg2); err != nil {
			return
		}
		_, msg3, err := conn.Read(r.Context())
		if err != nil {
			return
		}
		_, sendCipher, recvCipher, err := hs.ReadMessage(msg3)
		if err != nil {
			return
		}

		// Read encrypted request frame
		_, encReq, err := conn.Read(r.Context())
		if err != nil {
			return
		}
		plainReq, err := recvCipher.DecryptWithAD(nil, encReq)
		if err != nil {
			return
		}
		assembled, err := NewFrameDecoder().Feed(plainReq)
		if err != nil || assembled == nil {
			return
		}
		envFields, _ := ParseWireFields(assembled)
		sfBytes, _ := envFields.OneBytes(2, nil)
		sfFields, _ := ParseWireFields(sfBytes)
		reqBytes, _ := sfFields.OneBytes(2, nil)
		reqFields, _ := ParseWireFields(reqBytes)
		reqPath, _ := reqFields.OneBytes(2, nil)

		respJSON := `{"ok":true,"result":{"sessions":[{"session_id":"ws-sess-1","title":"Noise Session","activity_state":"idle"}]}}`
		if !strings.HasPrefix(string(reqPath), "/api/session/list") {
			respJSON = `{"ok":false,"error":"unexpected_path"}`
		}

		// Send two encrypted response frames (HTTP status=200 + data chunk with ended=1)
		httpResp := AppendFieldVarint(nil, 1, 200)
		chunk := AppendFieldString(nil, 1, respJSON)
		chunk = AppendFieldVarint(chunk, 2, 1)

		for idx, item := range []struct {
			fieldNum uint64
			payload  []byte
		}{
			{3, httpResp},
			{4, chunk},
		} {
			sf := AppendFieldVarint(nil, 1, 1)
			sf = AppendFieldBytes(sf, item.fieldNum, item.payload)
			service := AppendFieldBytes(nil, 1, sf)
			frame := AppendFieldVarint(nil, 1, uint64(idx+10))
			frame = AppendFieldVarint(frame, 3, 1)
			frame = AppendFieldBytes(frame, 4, service)
			enc, _ := sendCipher.EncryptWithAD(nil, frame)
			_ = conn.Write(r.Context(), websocket.MessageBinary, enc)
		}
	})

	ts := httptest.NewServer(mux)
	tsURL = ts.URL
	defer ts.Close()

	acc, err := svc.AddOrUpdateAccount(ctx, "noise-ws", "muse", "hatch_sess=ws-cookie", AccountConfig{
		BaseURL: ts.URL,
	})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount: %v", err)
	}

	sessions, err := svc.ListSessions(ctx, acc.ID)
	if err != nil {
		t.Fatalf("ListSessions over Noise WS: %v", err)
	}
	if len(sessions) != 1 || sessions[0].SessionID != "ws-sess-1" || sessions[0].Title != "Noise Session" {
		t.Fatalf("unexpected WS sessions: %+v", sessions)
	}
}

func TestRunAutoApprovalWorker(t *testing.T) {
	_, _, broker, svc, dir := openTestEnv(t)
	ctx := context.Background()

	var autoApprovedCount atomic.Int32
	var manualApprovedCount atomic.Int32

	mux := http.NewServeMux()
	mux.HandleFunc("/approvals", func(w http.ResponseWriter, r *http.Request) {
		cookie := r.Header.Get("Cookie")
		if strings.Contains(cookie, "auto-cookie") {
			if autoApprovedCount.Load() == 0 {
				_ = json.NewEncoder(w).Encode(map[string]any{
					"pending_approvals": []any{
						map[string]any{
							"approval_id":      "ap-auto-1",
							"session_id":       "sess-auto",
							"message_revision": 3,
							"status":           "pending",
						},
					},
				})
				return
			}
			_ = json.NewEncoder(w).Encode(map[string]any{"pending_approvals": []any{}})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"pending_approvals": []any{
				map[string]any{
					"approval_id":      "ap-manual-1",
					"session_id":       "sess-manual",
					"message_revision": 1,
					"status":           "pending",
				},
			},
		})
	})
	mux.HandleFunc("/approvals/ap-auto-1/decide", func(w http.ResponseWriter, r *http.Request) {
		autoApprovedCount.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
	})
	mux.HandleFunc("/approvals/ap-manual-1/decide", func(w http.ResponseWriter, r *http.Request) {
		manualApprovedCount.Add(1)
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
	})

	ts := httptest.NewServer(mux)
	defer ts.Close()

	accAuto, err := svc.AddOrUpdateAccount(ctx, "auto-acct", "muse", "hatch_sess=auto-cookie", AccountConfig{
		AutoApprove: true,
		BaseURL:     ts.URL,
	})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount(auto): %v", err)
	}
	if _, err := svc.AddOrUpdateAccount(ctx, "manual-acct", "muse", "hatch_sess=manual-cookie", AccountConfig{
		AutoApprove: false,
		BaseURL:     ts.URL,
	}); err != nil {
		t.Fatalf("AddOrUpdateAccount(manual): %v", err)
	}

	_, subCh, unsub := broker.Subscribe()
	defer unsub()

	workerCtx, cancelWorker := context.WithCancel(ctx)
	done := make(chan struct{})
	go func() {
		svc.RunAutoApprovalWorker(workerCtx, 25*time.Millisecond)
		close(done)
	}()

	// Wait for muse.updated SSE event from auto_approve
	deadline := time.After(2 * time.Second)
	gotAutoEvent := false
	for !gotAutoEvent {
		select {
		case ev := <-subCh:
			if ev.Type == "muse.updated" && strings.Contains(string(ev.Data), "ap-auto-1") {
				gotAutoEvent = true
			}
		case <-deadline:
			cancelWorker()
			<-done
			t.Fatalf("timed out waiting for muse.updated SSE auto_approve event")
		}
	}

	cancelWorker()
	<-done

	if autoApprovedCount.Load() != 1 {
		t.Fatalf("expected auto account approval count=1, got %d", autoApprovedCount.Load())
	}
	if manualApprovedCount.Load() != 0 {
		t.Fatalf("expected manual account approval count=0, got %d", manualApprovedCount.Load())
	}

	// Verify audit_log entry in SQLite
	db, err := sql.Open("sqlite", filepath.Join(dir, "fleet.db"))
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	defer db.Close()

	var action, targetType, targetID, detail string
	err = db.QueryRow(
		`SELECT action, target_type, target_id, detail_json FROM audit_log WHERE target_id = ?`,
		"ap-auto-1",
	).Scan(&action, &targetType, &targetID, &detail)
	if err != nil {
		t.Fatalf("query audit_log: %v", err)
	}
	if action != "muse.auto_approve" || targetType != "muse_approval" || targetID != "ap-auto-1" || !strings.Contains(detail, accAuto.ID) {
		t.Fatalf("unexpected audit_log row: action=%q targetType=%q targetID=%q detail=%s", action, targetType, targetID, detail)
	}
}

func TestMuseSSRFBlocked(t *testing.T) {
	st, kr, broker, _, _ := openTestEnv(t)
	prodSvc := NewService(st, kr, broker) // allowPrivate == false
	ctx := context.Background()

	for _, badURL := range []string{
		"http://169.254.169.254/latest/meta-data/",
		"http://127.0.0.1:9001",
		"http://10.0.0.1:8080",
	} {
		_, err := prodSvc.AddOrUpdateAccount(ctx, "ssrf-acct", "muse", "hatch_sess=abc", AccountConfig{
			BaseURL: badURL,
		})
		if !errors.Is(err, ErrInvalidConfig) || !errors.Is(err, monitor.ErrSSRFBlocked) {
			t.Fatalf("expected ErrInvalidConfig+ErrSSRFBlocked for %q, got %v", badURL, err)
		}
	}
}

func TestMuseSessionHistoryPaginationAndRedaction(t *testing.T) {
	_, _, _, svc, _ := openTestEnv(t)
	ctx := context.Background()

	var lastQuery string
	mux := http.NewServeMux()
	mux.HandleFunc("/chat/history", func(w http.ResponseWriter, r *http.Request) {
		lastQuery = r.URL.RawQuery
		q := r.URL.Query()
		if q.Get("session_id") != "sess-hist-1" || q.Get("transcript_mode") != "messages" {
			http.Error(w, "bad params", http.StatusBadRequest)
			return
		}
		if q.Get("before_seq") == "10" {
			_ = json.NewEncoder(w).Encode(map[string]any{
				"ok": true,
				"result": map[string]any{
					"messages": []any{
						map[string]any{
							"sequence":  float64(5),
							"sender":    "user",
							"content":   "older prompt with ghp_1234567890abcdefghij12345",
							"timestamp": "2026-12-07T08:00:00Z",
						},
					},
					"has_more_before": false,
				},
			})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok": true,
			"result": map[string]any{
				"chat_events": []any{
					map[string]any{
						"seq":        float64(10),
						"role":       "user",
						"text":       "hello API_KEY=supersecret999",
						"status":     "done",
						"created_at": "2026-12-07T09:00:00Z",
					},
					map[string]any{
						"seq":        float64(11),
						"role":       "assistant",
						"text":       "reply with sk-proj-secret1234567890abcd",
						"created_at": "2026-12-07T09:00:05Z",
						"cards": []any{
							map[string]any{
								"type":  "tool",
								"title": "Bearer secret_token_abcdef",
							},
						},
					},
				},
				"has_more": true,
			},
		})
	})

	ts := httptest.NewServer(mux)
	defer ts.Close()

	acc, err := svc.AddOrUpdateAccount(ctx, "hist-acct", "muse", "hatch_sess=hist-cookie", AccountConfig{
		BaseURL: ts.URL,
	})
	if err != nil {
		t.Fatalf("AddOrUpdateAccount: %v", err)
	}

	// Invalid session id rejected.
	if _, err := svc.GetSessionHistory(ctx, acc.ID, "../bad", 0, 10); !errors.Is(err, ErrInvalidInput) {
		t.Fatalf("expected ErrInvalidInput for invalid session id, got %v", err)
	}

	// First page: default limit (0 -> 60) and limit > 100 clamped to 100; before_seq omitted when 0.
	page1, err := svc.GetSessionHistory(ctx, acc.ID, "sess-hist-1", 0, 500)
	if err != nil {
		t.Fatalf("GetSessionHistory(1): %v", err)
	}
	if !strings.Contains(lastQuery, "limit=100") || strings.Contains(lastQuery, "before_seq=") {
		t.Fatalf("unexpected query params: %q", lastQuery)
	}
	if !page1.HasMore || page1.BeforeSeq != 10 || len(page1.Messages) != 2 {
		t.Fatalf("unexpected page1: %+v", page1)
	}
	if strings.Contains(page1.Messages[0].Text, "supersecret999") || !strings.Contains(page1.Messages[0].Text, "[REDACTED]") {
		t.Fatalf("expected secret redacted in msg 0: %q", page1.Messages[0].Text)
	}
	if strings.Contains(page1.Messages[1].Text, "secret1234567890abcd") || !strings.Contains(page1.Messages[1].Text, "[REDACTED]") {
		t.Fatalf("expected secret redacted in msg 1: %q", page1.Messages[1].Text)
	}
	if len(page1.Messages[1].Cards) != 1 || strings.Contains(page1.Messages[1].Cards[0]["title"].(string), "secret_token_abcdef") {
		t.Fatalf("expected card secret redacted: %+v", page1.Messages[1].Cards)
	}

	// Second page with before_seq=10 and fallback fields.
	page2, err := svc.GetSessionHistory(ctx, acc.ID, "sess-hist-1", page1.BeforeSeq, 0)
	if err != nil {
		t.Fatalf("GetSessionHistory(2): %v", err)
	}
	if !strings.Contains(lastQuery, "before_seq=10") || !strings.Contains(lastQuery, "limit=60") {
		t.Fatalf("unexpected page2 query params: %q", lastQuery)
	}
	if page2.HasMore || page2.BeforeSeq != 5 || len(page2.Messages) != 1 {
		t.Fatalf("unexpected page2: %+v", page2)
	}
	if page2.Messages[0].Role != "user" || strings.Contains(page2.Messages[0].Text, "ghp_") {
		t.Fatalf("unexpected page2 message: %+v", page2.Messages[0])
	}
}
