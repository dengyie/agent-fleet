package muse

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/google/uuid"
)

func (s *Service) AddOrUpdateAccount(ctx context.Context, name, provider, rawCookie string, cfg AccountConfig) (AccountDTO, error) {
	if s == nil || s.store == nil || s.kr == nil {
		return AccountDTO{}, errors.New("muse service is not initialized")
	}
	name = strings.TrimSpace(name)
	if name == "" {
		return AccountDTO{}, fmt.Errorf("%w: account name is required", ErrInvalidInput)
	}
	provider = strings.TrimSpace(provider)
	if provider == "" {
		provider = "muse"
	}
	cookieHeader, err := normalizeAccountCookie(rawCookie)
	if err != nil {
		return AccountDTO{}, err
	}
	baseURL, _, err := validateBaseURL(cfg.BaseURL, s.allowPrivate)
	if err != nil {
		return AccountDTO{}, err
	}
	cfg.BaseURL = baseURL

	credPlain, err := json.Marshal(storedCredentials{Cookie: cookieHeader})
	if err != nil {
		return AccountDTO{}, fmt.Errorf("marshal credentials: %w", err)
	}
	credEnc, err := s.kr.Encrypt(credPlain, credentialsAAD)
	if err != nil {
		return AccountDTO{}, fmt.Errorf("encrypt credentials: %w", err)
	}
	cfgRaw, err := json.Marshal(cfg)
	if err != nil {
		return AccountDTO{}, fmt.Errorf("marshal account config: %w", err)
	}

	rec, err := s.store.UpsertMuseAccount(ctx, store.MuseAccountRecord{
		Name:           name,
		Provider:       provider,
		CredentialsEnc: credEnc,
		ConfigJSON:     cfgRaw,
		Status:         "active",
	})
	if err != nil {
		return AccountDTO{}, err
	}
	s.invalidateClient(rec.ID)

	dto := recordToDTO(rec)
	s.publishUpdated(dto.ID, "upsert", dto)
	return dto, nil
}

// ListAccounts returns all stored Muse accounts as sanitized AccountDTO values.
func (s *Service) ListAccounts(ctx context.Context) ([]AccountDTO, error) {
	if s == nil || s.store == nil {
		return nil, errors.New("muse service is not initialized")
	}
	recs, err := s.store.ListMuseAccounts(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]AccountDTO, 0, len(recs))
	for _, rec := range recs {
		out = append(out, recordToDTO(rec))
	}
	return out, nil
}

// UpdateAccountConfig updates an account's config_json and/or status while preserving existing BaseURL when empty.
func (s *Service) UpdateAccountConfig(ctx context.Context, id string, cfg AccountConfig, status string) error {
	if s == nil || s.store == nil {
		return errors.New("muse service is not initialized")
	}
	id = strings.TrimSpace(id)
	if id == "" {
		return fmt.Errorf("%w: account id is required", ErrInvalidInput)
	}
	existing, err := s.store.GetMuseAccount(ctx, id)
	if err != nil {
		return err
	}

	existingCfg := parseAccountConfig(existing.ConfigJSON)
	if strings.TrimSpace(cfg.BaseURL) == "" {
		cfg.BaseURL = existingCfg.BaseURL
	} else {
		validated, _, err := validateBaseURL(cfg.BaseURL, s.allowPrivate)
		if err != nil {
			return err
		}
		cfg.BaseURL = validated
	}

	cfgRaw, err := json.Marshal(cfg)
	if err != nil {
		return fmt.Errorf("marshal account config: %w", err)
	}
	if err := s.store.UpdateMuseAccountConfig(ctx, id, cfgRaw, strings.TrimSpace(status)); err != nil {
		return err
	}
	s.invalidateClient(id)
	s.publishUpdated(id, "config_updated", map[string]any{"id": id})
	return nil
}

// DeleteAccount removes a Muse account by ID and evicts its cached client.
func (s *Service) DeleteAccount(ctx context.Context, id string) error {
	if s == nil || s.store == nil {
		return errors.New("muse service is not initialized")
	}
	id = strings.TrimSpace(id)
	if id == "" {
		return fmt.Errorf("%w: account id is required", ErrInvalidInput)
	}
	if err := s.store.DeleteMuseAccount(ctx, id); err != nil {
		return err
	}
	s.invalidateClient(id)
	s.publishUpdated(id, "deleted", map[string]any{"id": id})
	return nil
}

// ListSessions fetches and normalizes the active Muse sessions and peer sidechats for accountID.
func (s *Service) ListSessions(ctx context.Context, accountID string) ([]MuseSession, error) {
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, err
	}
	res, err := client.RequestJSON(ctx, http.MethodGet, "/api/session/list", map[string]any{
		"include_peer_sidechats": true,
	}, RequestOptions{MaxResponseBytes: 2 * 1024 * 1024})
	if err != nil {
		return nil, err
	}
	rawSessions, _ := res["sessions"].([]any)
	sessions := make([]MuseSession, 0, len(rawSessions))
	for _, item := range rawSessions {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		sessions = append(sessions, normalizeSession(m))
	}
	return sessions, nil
}

// GetSessionHistory fetches and normalizes paginated conversation history for sessionID.
func (s *Service) GetSessionHistory(ctx context.Context, accountID, sessionID string, beforeSeq int64, limit int) (MuseHistoryPage, error) {
	if !identifierRe.MatchString(sessionID) {
		return MuseHistoryPage{}, fmt.Errorf("%w: invalid session id", ErrInvalidInput)
	}
	if limit <= 0 {
		limit = 60
	} else if limit > 100 {
		limit = 100
	}

	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return MuseHistoryPage{}, err
	}

	params := map[string]any{
		"session_id":      sessionID,
		"limit":           limit,
		"transcript_mode": "messages",
	}
	if beforeSeq > 0 {
		params["before_seq"] = beforeSeq
	}

	res, err := client.RequestJSON(ctx, http.MethodGet, "/chat/history", params, RequestOptions{
		MaxResponseBytes: 512 * 1024,
	})
	if err != nil {
		return MuseHistoryPage{}, err
	}

	rawList, _ := res["chat_events"].([]any)
	if len(rawList) == 0 {
		if msgs, ok := res["messages"].([]any); ok {
			rawList = msgs
		} else if evs, ok := res["events"].([]any); ok {
			rawList = evs
		}
	}

	messages := make([]MuseHistoryMessage, 0, len(rawList))
	var minSeq int64
	for _, item := range rawList {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		msg := normalizeHistoryMessage(m)
		if msg.Seq > 0 && (minSeq == 0 || msg.Seq < minSeq) {
			minSeq = msg.Seq
		}
		messages = append(messages, msg)
	}

	hasMore := extractBool(res, "has_more", "has_more_before")
	nextBefore := extractInt64(res, "next_before_seq", "before_seq")
	if nextBefore <= 0 {
		nextBefore = minSeq
	}

	return MuseHistoryPage{
		Messages:  messages,
		HasMore:   hasMore,
		BeforeSeq: nextBefore,
	}, nil
}

// SendMessage dispatches a chat message to sessionID, deduplicating retries with the same clientToken.
func (s *Service) SendMessage(ctx context.Context, accountID, sessionID, text, clientToken string) (map[string]any, error) {
	if !identifierRe.MatchString(sessionID) {
		return nil, fmt.Errorf("%w: invalid session id", ErrInvalidInput)
	}
	if strings.TrimSpace(text) == "" || len(text) > maxMessageTextLen {
		return nil, fmt.Errorf("%w: message text must be between 1 and %d bytes", ErrInvalidInput, maxMessageTextLen)
	}

	tokenKey := ""
	textHash := hashString(text)
	if strings.TrimSpace(clientToken) != "" {
		clientToken = strings.TrimSpace(clientToken)
		tokenKey = accountID + "\x00" + clientToken
		if cached, hit, err := s.checkIdempotency(tokenKey, sessionID, textHash); err != nil {
			return nil, err
		} else if hit {
			return cached, nil
		}
		release := s.acquireInFlightLock(tokenKey)
		defer release()
		if cached, hit, err := s.checkIdempotency(tokenKey, sessionID, textHash); err != nil {
			return nil, err
		} else if hit {
			return cached, nil
		}
	}

	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, err
	}

	nodeID := uuid.NewSHA1(uuid.NameSpaceURL, []byte("agent-fleet:muse:"+accountID)).String()
	params := map[string]any{
		"message":      text,
		"session_id":   sessionID,
		"capabilities": []string{"chat_cancel", "delta_stream"},
		"node_id":      nodeID,
	}
	res, err := client.RequestJSON(ctx, http.MethodPost, "/chat/stream", params, RequestOptions{
		Subscription: true,
	})
	if err != nil {
		return nil, err
	}
	if res == nil {
		res = map[string]any{}
	}
	if tokenKey != "" {
		s.storeIdempotency(tokenKey, sessionID, textHash, res)
	}
	return cloneMap(res), nil
}

// StopSession cancels an active Muse generation turn for sessionID.
func (s *Service) StopSession(ctx context.Context, accountID, sessionID string) error {
	if !identifierRe.MatchString(sessionID) {
		return fmt.Errorf("%w: invalid session id", ErrInvalidInput)
	}
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return err
	}
	_, err = client.RequestJSON(ctx, http.MethodPost, "/chat/cancel", map[string]any{
		"session_id": sessionID,
	}, RequestOptions{})
	return err
}

// ListApprovals fetches pending permission approvals for accountID (service=1).
func (s *Service) ListApprovals(ctx context.Context, accountID string) ([]MuseApproval, error) {
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, err
	}
	res, err := client.RequestJSON(ctx, http.MethodGet, "/approvals", nil, RequestOptions{
		Service:          1,
		MaxResponseBytes: 512 * 1024,
	})
	if err != nil {
		return nil, err
	}
	rawList, ok := res["pending_approvals"].([]any)
	if !ok {
		rawList, _ = res["pending"].([]any)
	}
	approvals := make([]MuseApproval, 0, len(rawList))
	for _, item := range rawList {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		ap := normalizeApproval(m)
		if ap.ApprovalID == "" {
			continue
		}
		s.rememberApprovalRevision(accountID, ap.ApprovalID, ap.MessageRevision)
		approvals = append(approvals, ap)
	}
	return approvals, nil
}

// DecideApproval approves or denies a pending Muse permission request.
func (s *Service) DecideApproval(ctx context.Context, accountID, approvalID string, approved bool) error {
	if !identifierRe.MatchString(approvalID) {
		return fmt.Errorf("%w: invalid approval id", ErrInvalidInput)
	}
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return err
	}
	decision := "deny"
	reason := "Agent Fleet denied"
	if approved {
		decision = "allow_once"
		reason = "Agent Fleet approved"
	}
	rev := s.getApprovalRevision(accountID, approvalID)
	_, err = client.RequestJSON(ctx, http.MethodPost, "/approvals/"+approvalID+"/decide", map[string]any{
		"decision":                  decision,
		"expected_message_revision": rev,
		"notification_channel":      "ui",
		"reason":                    reason,
	}, RequestOptions{Service: 1})
	return err
}

// FetchScreenshot retrieves the cloud browser screenshot for accountID, strictly bounded to 8 MiB.
func (s *Service) FetchScreenshot(ctx context.Context, accountID string) ([]byte, string, error) {
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, "", err
	}
	return client.FetchScreenshot(ctx)
}

func (s *Service) getClient(ctx context.Context, accountID string) (*Client, error) {
	if s == nil || s.store == nil || s.kr == nil {
		return nil, errors.New("muse service is not initialized")
	}
	accountID = strings.TrimSpace(accountID)
	if accountID == "" {
		return nil, fmt.Errorf("%w: account id is required", ErrInvalidInput)
	}
	rec, err := s.store.GetMuseAccount(ctx, accountID)
	if err != nil {
		return nil, err
	}
	if rec.Status == "disabled" {
		return nil, ErrAccountDisabled
	}

	cfgRaw := string(rec.ConfigJSON)
	s.clientsMu.Lock()
	if cached, ok := s.clients[accountID]; ok && cached.updatedAt.Equal(rec.UpdatedAt) && cached.configRaw == cfgRaw {
		s.clientsMu.Unlock()
		return cached.client, nil
	}
	s.clientsMu.Unlock()

	plain, err := s.kr.Decrypt(rec.CredentialsEnc, credentialsAAD)
	if err != nil {
		return nil, fmt.Errorf("decrypt muse credentials: %w", err)
	}
	var creds storedCredentials
	if err := json.Unmarshal(plain, &creds); err != nil {
		return nil, fmt.Errorf("decode muse credentials: %w", err)
	}
	cfg := parseAccountConfig(rec.ConfigJSON)
	client, err := newClient(creds.Cookie, cfg, s.allowPrivate)
	if err != nil {
		return nil, err
	}

	s.clientsMu.Lock()
	s.clients[accountID] = &cachedAccountClient{
		updatedAt: rec.UpdatedAt,
		configRaw: cfgRaw,
		client:    client,
	}
	s.clientsMu.Unlock()
	return client, nil
}

func (s *Service) invalidateClient(accountID string) {
	s.clientsMu.Lock()
	delete(s.clients, accountID)
	s.clientsMu.Unlock()
}

func (s *Service) publishUpdated(accountID, action string, extra any) {
	if s == nil || s.broker == nil {
		return
	}
	s.broker.Publish("muse.updated", map[string]any{
		"account_id": accountID,
		"action":     action,
		"account":    extra,
	})
}

func (s *Service) checkIdempotency(key, sessionID, textHash string) (map[string]any, bool, error) {
	s.msgMu.Lock()
	defer s.msgMu.Unlock()
	entry, ok := s.msgTokens[key]
	if !ok {
		return nil, false, nil
	}
	if entry.sessionID != sessionID || entry.textHash != textHash {
		return nil, false, ErrIdempotencyConflict
	}
	return cloneMap(entry.result), true, nil
}

func (s *Service) storeIdempotency(key, sessionID, textHash string, result map[string]any) {
	s.msgMu.Lock()
	defer s.msgMu.Unlock()
	if len(s.msgTokens) >= maxIdempotencyCache {
		clear(s.msgTokens)
	}
	s.msgTokens[key] = idempotencyEntry{
		sessionID: sessionID,
		textHash:  textHash,
		result:    cloneMap(result),
	}
}

func (s *Service) acquireInFlightLock(key string) func() {
	s.msgMu.Lock()
	if s.msgInFly == nil {
		s.msgInFly = make(map[string]*inFlightEntry)
	}
	entry, ok := s.msgInFly[key]
	if !ok {
		entry = &inFlightEntry{}
		s.msgInFly[key] = entry
	}
	entry.refs++
	s.msgMu.Unlock()

	entry.mu.Lock()
	return func() {
		entry.mu.Unlock()
		s.msgMu.Lock()
		entry.refs--
		if entry.refs <= 0 {
			delete(s.msgInFly, key)
		}
		s.msgMu.Unlock()
	}
}

func (s *Service) rememberApprovalRevision(accountID, approvalID string, rev int64) {
	key := accountID + "\x00" + approvalID
	s.revMu.Lock()
	defer s.revMu.Unlock()
	if _, exists := s.approvalRevisions[key]; !exists {
		if len(s.approvalRevisions) >= maxIdempotencyCache && len(s.approvalRevOrder) > 0 {
			dropCount := maxIdempotencyCache / 4
			if dropCount < 1 {
				dropCount = 1
			}
			if dropCount > len(s.approvalRevOrder) {
				dropCount = len(s.approvalRevOrder)
			}
			for _, oldKey := range s.approvalRevOrder[:dropCount] {
				delete(s.approvalRevisions, oldKey)
			}
			s.approvalRevOrder = append([]string(nil), s.approvalRevOrder[dropCount:]...)
		}
		s.approvalRevOrder = append(s.approvalRevOrder, key)
	}
	s.approvalRevisions[key] = rev
}

func (s *Service) getApprovalRevision(accountID, approvalID string) int64 {
	s.revMu.Lock()
	defer s.revMu.Unlock()
	return s.approvalRevisions[accountID+"\x00"+approvalID]
}

// RequestJSON performs a single bounded Muse RPC over Noise/WebSocket (or direct HTTP on custom mock bases).
