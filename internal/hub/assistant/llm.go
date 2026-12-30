package assistant

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"sort"
	"strings"
	"syscall"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	// SettingsKeyModels is the store settings key where encrypted LLM model profiles are stored.
	SettingsKeyModels = "llm.models"

	ProviderOpenAI    = "openai"
	ProviderAnthropic = "anthropic"

	defaultMaxToolIterations = 6
	defaultHistoryLimit      = 50
	defaultAnthropicMaxToks  = 4096
)

// ModelProfile configures an LLM provider endpoint and model for the Hub Assistant.
type ModelProfile struct {
	ID        string `json:"id"`
	Name      string `json:"name"`
	Provider  string `json:"provider"` // "openai" | "anthropic"
	BaseURL   string `json:"base_url"`
	APIKey    string `json:"api_key"`
	Model     string `json:"model"`
	MaxTokens int    `json:"max_tokens"`
	IsDefault bool   `json:"is_default"`
}

type encryptedModelsEnvelope struct {
	Version    int    `json:"v"`
	Ciphertext string `json:"ciphertext"`
}

// SaveModels encrypts and persists the model profiles under settings key "llm.models".
func SaveModels(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing, models []ModelProfile) error {
	if st == nil {
		return errors.New("store must not be nil")
	}
	if keyRing == nil {
		return errors.New("keyRing must not be nil")
	}

	normalized := make([]ModelProfile, len(models))
	for i, m := range models {
		m.ID = strings.TrimSpace(m.ID)
		if m.ID == "" {
			m.ID = uuid.NewString()
		}
		m.Name = strings.TrimSpace(m.Name)
		m.Provider = strings.ToLower(strings.TrimSpace(m.Provider))
		m.BaseURL = strings.TrimRight(strings.TrimSpace(m.BaseURL), "/")
		m.Model = strings.TrimSpace(m.Model)
		normalized[i] = m
	}

	plaintext, err := json.Marshal(normalized)
	if err != nil {
		return fmt.Errorf("marshal model profiles: %w", err)
	}
	ciphertext, err := keyRing.Encrypt(plaintext, SettingsKeyModels)
	if err != nil {
		return fmt.Errorf("encrypt model profiles: %w", err)
	}

	envBytes, err := json.Marshal(encryptedModelsEnvelope{
		Version:    1,
		Ciphertext: base64.StdEncoding.EncodeToString(ciphertext),
	})
	if err != nil {
		return fmt.Errorf("marshal encrypted model envelope: %w", err)
	}
	return st.SetSetting(ctx, SettingsKeyModels, envBytes, true)
}

// LoadModels loads and decrypts the configured LLM model profiles from settings.
// Returns nil, nil when no models have been saved yet.
func LoadModels(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing) ([]ModelProfile, error) {
	if st == nil {
		return nil, errors.New("store must not be nil")
	}
	rec, err := st.GetSetting(ctx, SettingsKeyModels)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return nil, nil
		}
		return nil, err
	}

	var rawJSON []byte
	if rec.Encrypted {
		if keyRing == nil {
			return nil, errors.New("keyRing must not be nil to decrypt models")
		}
		var env encryptedModelsEnvelope
		if err := json.Unmarshal(rec.ValueJSON, &env); err != nil {
			return nil, fmt.Errorf("unmarshal encrypted model envelope: %w", err)
		}
		ciphertext, err := base64.StdEncoding.DecodeString(env.Ciphertext)
		if err != nil {
			return nil, fmt.Errorf("decode encrypted models base64: %w", err)
		}
		rawJSON, err = keyRing.Decrypt(ciphertext, SettingsKeyModels)
		if err != nil {
			return nil, fmt.Errorf("decrypt model profiles: %w", err)
		}
	} else {
		rawJSON = rec.ValueJSON
	}

	if len(bytes.TrimSpace(rawJSON)) == 0 || string(bytes.TrimSpace(rawJSON)) == "{}" {
		return nil, nil
	}
	var models []ModelProfile
	if err := json.Unmarshal(rawJSON, &models); err != nil {
		return nil, fmt.Errorf("unmarshal model profiles: %w", err)
	}
	return models, nil
}

// MaskedModels returns a copy of models with API keys masked as "***" + last 4 characters.
func MaskedModels(models []ModelProfile) []ModelProfile {
	if models == nil {
		return nil
	}
	out := make([]ModelProfile, len(models))
	for i, m := range models {
		m.APIKey = maskAPIKey(m.APIKey)
		out[i] = m
	}
	return out
}

func maskAPIKey(key string) string {
	if key == "" {
		return ""
	}
	if len(key) <= 4 {
		return "***"
	}
	return "***" + key[len(key)-4:]
}

// ServiceConfig configures the Hub Assistant LLM Service.
type ServiceConfig struct {
	Store        *store.Store
	KeyRing      *hubcrypto.KeyRing
	Dispatcher   CommandDispatcher
	Workflows    WorkflowCreator
	MCP          MCPCaller
	HTTPClient   *http.Client
	MaxTurns     int
	HistoryLimit int
	SystemPrompt string
}

// ExecutedToolCall records the input, output, error, and latency of a single tool invocation.
type ExecutedToolCall struct {
	ID         string `json:"id,omitempty"`
	Name       string `json:"name"`
	Arguments  any    `json:"arguments"`
	Result     string `json:"result,omitempty"`
	Error      string `json:"error,omitempty"`
	DurationMs int64  `json:"duration_ms"`
}

// ChatRequest represents one user turn sent to the Hub Assistant.
type ChatRequest struct {
	SessionID string        `json:"session_id"`
	Prompt    string        `json:"prompt"`
	ModelID   string        `json:"model_id,omitempty"`
	Profile   *ModelProfile `json:"-"`
}

// ChatResult summarizes the persisted assistant reply and cumulative token usage.
type ChatResult struct {
	Message   store.AssistantMessageRecord `json:"message"`
	TokensIn  int64                        `json:"tokens_in"`
	TokensOut int64                        `json:"tokens_out"`
	ToolCalls int                          `json:"tool_calls"`
}

// Service manages Hub Assistant conversations, tool execution, SSE streaming, and usage tracking.
type Service struct {
	store        *store.Store
	keyRing      *hubcrypto.KeyRing
	tools        *ToolBroker
	httpClient   *http.Client
	maxTurns     int
	historyLimit int
	systemPrompt string
}

// NewService constructs an Assistant Service from cfg.
func NewService(cfg ServiceConfig) *Service {
	maxTurns := cfg.MaxTurns
	if maxTurns <= 0 {
		maxTurns = defaultMaxToolIterations
	}
	histLimit := cfg.HistoryLimit
	if histLimit <= 0 {
		histLimit = defaultHistoryLimit
	}
	client := cfg.HTTPClient
	if client == nil {
		client = newDefaultLLMHTTPClient()
	}
	broker := NewToolBroker(cfg.Store, cfg.Dispatcher, cfg.Workflows)
	if cfg.MCP != nil {
		broker.SetMCP(cfg.MCP)
	}
	return &Service{
		store:        cfg.Store,
		keyRing:      cfg.KeyRing,
		tools:        broker,
		httpClient:   client,
		maxTurns:     maxTurns,
		historyLimit: histLimit,
		systemPrompt: strings.TrimSpace(cfg.SystemPrompt),
	}
}

// SetMCP updates the external MCP caller used by the assistant tool broker and prompt context.
func (s *Service) SetMCP(caller MCPCaller) {
	if s == nil || s.tools == nil {
		return
	}
	s.tools.SetMCP(caller)
}

func newDefaultLLMHTTPClient() *http.Client {
	dialer := &net.Dialer{
		Timeout:   15 * time.Second,
		KeepAlive: 30 * time.Second,
		Control: func(_, address string, _ syscall.RawConn) error {
			host, _, err := net.SplitHostPort(address)
			if err != nil {
				host = address
			}
			addr, parseErr := netip.ParseAddr(host)
			if parseErr != nil {
				return fmt.Errorf("%w: invalid dialed IP %q", monitor.ErrSSRFBlocked, host)
			}
			return validateModelAddr(addr)
		},
	}
	transport := &http.Transport{
		Proxy:                 http.ProxyFromEnvironment,
		DialContext:           dialer.DialContext,
		ForceAttemptHTTP2:     true,
		MaxIdleConns:          32,
		IdleConnTimeout:       30 * time.Second,
		TLSHandshakeTimeout:   15 * time.Second,
		ResponseHeaderTimeout: 90 * time.Second,
	}
	return &http.Client{
		Timeout:   180 * time.Second,
		Transport: transport,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 5 {
				return errors.New("stopped after 5 redirects")
			}
			return ValidateModelBaseURL(req.URL.String())
		},
	}
}

// ValidateModelBaseURL validates a custom LLM provider BaseURL, allowing loopback/LAN hosts
// for local model runners while unconditionally blocking cloud metadata, link-local, and unspecified IPs.
func ValidateModelBaseURL(rawURL string) error {
	trimmed := strings.TrimSpace(rawURL)
	if trimmed == "" {
		return nil
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return fmt.Errorf("%w: parse url: %v", monitor.ErrSSRFBlocked, err)
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme != "http" && scheme != "https" {
		return fmt.Errorf("%w: unsupported scheme %q", monitor.ErrSSRFBlocked, u.Scheme)
	}
	host := strings.ToLower(strings.TrimSpace(u.Hostname()))
	if host == "" {
		return fmt.Errorf("%w: missing host", monitor.ErrSSRFBlocked)
	}
	if host == "metadata.google.internal" || host == "metadata" {
		return fmt.Errorf("%w: blocked metadata host %q", monitor.ErrSSRFBlocked, host)
	}
	if addr, err := netip.ParseAddr(host); err == nil {
		return validateModelAddr(addr)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	addrs, err := net.DefaultResolver.LookupNetIP(ctx, "ip", host)
	if err == nil {
		for _, addr := range addrs {
			if err := validateModelAddr(addr); err != nil {
				return err
			}
		}
	}
	return nil
}

func validateModelAddr(addr netip.Addr) error {
	addr = addr.Unmap()
	if !addr.IsValid() {
		return fmt.Errorf("%w: invalid IP address", monitor.ErrSSRFBlocked)
	}
	if addr.IsLinkLocalUnicast() ||
		addr.IsLinkLocalMulticast() ||
		addr.IsMulticast() ||
		addr.IsInterfaceLocalMulticast() ||
		addr.IsUnspecified() {
		return fmt.Errorf("%w: disallowed IP address %s", monitor.ErrSSRFBlocked, addr.String())
	}
	if addr.Is4() {
		b := addr.As4()
		if b[0] == 0 || (b[0] == 169 && b[1] == 254) || b == [4]byte{255, 255, 255, 255} {
			return fmt.Errorf("%w: disallowed IPv4 range %s", monitor.ErrSSRFBlocked, addr.String())
		}
	}
	// Block AWS IPv6 IMDS endpoint fd00:ec2::254 unconditionally.
	if addr == netip.MustParseAddr("fd00:ec2::254") {
		return fmt.Errorf("%w: disallowed metadata IPv6 address %s", monitor.ErrSSRFBlocked, addr.String())
	}
	return nil
}

// Tools returns the underlying ToolBroker.
func (s *Service) Tools() *ToolBroker {
	return s.tools
}

type chatMessage struct {
	Role       string
	Content    string
	ToolCalls  []toolCall
	ToolCallID string
	ToolName   string
}

type toolCall struct {
	ID        string
	Name      string
	Arguments string
}

type llmTurnResponse struct {
	Content   string
	Thinking  string
	ToolCalls []toolCall
	TokensIn  int64
	TokensOut int64
}

// Chat executes one Hub Assistant conversation turn, streaming events to onEvent,
// executing up to maxTurns bounded tool iterations, persisting messages, and recording usage.
func (s *Service) Chat(ctx context.Context, req ChatRequest, onEvent func(protocol.TranscriptEvent)) (ChatResult, error) {
	if s == nil || s.store == nil {
		return ChatResult{}, errors.New("assistant service store is not configured")
	}
	sessionID := strings.TrimSpace(req.SessionID)
	if sessionID == "" {
		return ChatResult{}, errors.New("session_id must not be empty")
	}
	prompt := strings.TrimSpace(req.Prompt)
	if prompt == "" {
		return ChatResult{}, errors.New("prompt must not be empty")
	}

	profile, err := s.resolveModel(ctx, req)
	if err != nil {
		return ChatResult{}, err
	}

	sess, err := s.ensureAssistantSession(ctx, sessionID)
	if err != nil {
		return ChatResult{}, err
	}

	history, err := s.store.ListAssistantMessages(ctx, sessionID, s.historyLimit)
	if err != nil {
		return ChatResult{}, fmt.Errorf("load assistant history: %w", err)
	}

	systemPrompt, err := s.buildSystemPrompt(ctx, sessionID)
	if err != nil {
		return ChatResult{}, err
	}

	if _, err := s.store.AppendAssistantMessage(ctx, store.AssistantMessageRecord{
		SessionID: sessionID,
		Role:      "user",
		Content:   prompt,
	}); err != nil {
		return ChatResult{}, fmt.Errorf("persist user message: %w", err)
	}

	messages := buildInitialMessages(systemPrompt, history, prompt)
	toolDefs := s.tools.Definitions()

	seq := sess.LastSeq
	emit := func(kind string, payload any) {
		if onEvent == nil {
			return
		}
		seq++
		raw, err := json.Marshal(payload)
		if err != nil {
			raw = []byte("{}")
		}
		onEvent(protocol.TranscriptEvent{
			EventID:   uuid.NewString(),
			SessionID: sessionID,
			Seq:       seq,
			Kind:      kind,
			Payload:   raw,
			EmittedAt: time.Now().UTC(),
		})
	}

	var (
		totalIn       int64
		totalOut      int64
		totalTools    int
		executedTools []ExecutedToolCall
		finalContent  string
		finalThinking string
	)

	for iter := 0; iter < s.maxTurns; iter++ {
		resp, err := s.streamTurn(ctx, profile, messages, toolDefs,
			func(delta string) {
				emit("assistant_delta", map[string]string{"text": delta})
			},
			func(thinkingDelta string) {
				emit("thinking", map[string]string{"text": thinkingDelta})
			},
		)
		if err != nil {
			if iter > 0 && (len(executedTools) > 0 || totalIn+totalOut > 0) {
				persistCtx, persistCancel := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
				defer persistCancel()
				partialMeta := map[string]any{
					"provider":      profile.Provider,
					"model":         profile.Model,
					"tokens_in":     totalIn,
					"tokens_out":    totalOut,
					"tool_calls":    totalTools,
					"partial_error": err.Error(),
				}
				if finalThinking != "" {
					partialMeta["thinking"] = finalThinking
				}
				partialMetaJSON, _ := json.Marshal(partialMeta)
				var partialToolsJSON json.RawMessage
				if len(executedTools) > 0 {
					if encoded, mErr := json.Marshal(executedTools); mErr == nil {
						partialToolsJSON = encoded
					}
				}
				partialContent := finalContent
				if strings.TrimSpace(partialContent) == "" {
					partialContent = fmt.Sprintf("Assistant stopped after %d tool call(s) due to error: %s", totalTools, err.Error())
				}
				_, _ = s.store.AppendAssistantMessage(persistCtx, store.AssistantMessageRecord{
					SessionID:    sessionID,
					Role:         "assistant",
					Content:      partialContent,
					MetadataJSON: partialMetaJSON,
					ToolCalls:    partialToolsJSON,
				})
				_ = s.store.RecordUsage(persistCtx, store.UsageRecord{
					SessionID: sessionID,
					Provider:  profile.Provider,
					Model:     profile.Model,
					TokensIn:  totalIn,
					TokensOut: totalOut,
				})
			}
			return ChatResult{}, err
		}

		totalIn += resp.TokensIn
		totalOut += resp.TokensOut
		if resp.Thinking != "" {
			if finalThinking != "" {
				finalThinking += "\n"
			}
			finalThinking += resp.Thinking
		}

		if len(resp.ToolCalls) == 0 {
			finalContent = resp.Content
			break
		}

		messages = append(messages, chatMessage{
			Role:      "assistant",
			Content:   resp.Content,
			ToolCalls: resp.ToolCalls,
		})

		for _, tc := range resp.ToolCalls {
			totalTools++
			emit("tool_call", map[string]any{
				"id":        tc.ID,
				"name":      tc.Name,
				"arguments": rawOrString(tc.Arguments),
			})

			execStart := time.Now()
			output, toolErr := s.tools.Execute(ctx, tc.Name, tc.Arguments)
			durMs := time.Since(execStart).Milliseconds()
			execRec := ExecutedToolCall{
				ID:         tc.ID,
				Name:       tc.Name,
				Arguments:  rawOrString(tc.Arguments),
				DurationMs: durMs,
			}
			isErr := false
			if toolErr != nil {
				isErr = true
				execRec.Error = toolErr.Error()
				errJSON, _ := json.Marshal(map[string]string{"error": toolErr.Error()})
				output = string(errJSON)
			} else {
				execRec.Result = output
			}
			executedTools = append(executedTools, execRec)

			emit("tool_result", map[string]any{
				"tool_call_id": tc.ID,
				"name":         tc.Name,
				"output":       output,
				"is_error":     isErr,
			})

			messages = append(messages, chatMessage{
				Role:       "tool",
				ToolCallID: tc.ID,
				ToolName:   tc.Name,
				Content:    output,
			})
		}

		if iter == s.maxTurns-1 {
			finalContent = resp.Content
			if strings.TrimSpace(finalContent) == "" {
				finalContent = "Reached maximum tool iterations."
			}
		}
	}

	metaMap := map[string]any{
		"provider":   profile.Provider,
		"model":      profile.Model,
		"tokens_in":  totalIn,
		"tokens_out": totalOut,
		"tool_calls": totalTools,
	}
	if finalThinking != "" {
		metaMap["thinking"] = finalThinking
	}
	metaJSON, _ := json.Marshal(metaMap)
	var toolCallsJSON json.RawMessage
	if len(executedTools) > 0 {
		if encoded, err := json.Marshal(executedTools); err == nil {
			toolCallsJSON = encoded
		}
	}

	assistantRec, err := s.store.AppendAssistantMessage(ctx, store.AssistantMessageRecord{
		SessionID:    sessionID,
		Role:         "assistant",
		Content:      finalContent,
		MetadataJSON: metaJSON,
		ToolCalls:    toolCallsJSON,
	})
	if err != nil {
		return ChatResult{}, fmt.Errorf("persist assistant message: %w", err)
	}

	emit("assistant_message", map[string]any{
		"id":         assistantRec.ID,
		"content":    finalContent,
		"tokens_in":  totalIn,
		"tokens_out": totalOut,
	})

	if err := s.store.RecordUsage(ctx, store.UsageRecord{
		SessionID: sessionID,
		Provider:  profile.Provider,
		Model:     profile.Model,
		TokensIn:  totalIn,
		TokensOut: totalOut,
	}); err != nil {
		return ChatResult{}, fmt.Errorf("record usage: %w", err)
	}

	return ChatResult{
		Message:   assistantRec,
		TokensIn:  totalIn,
		TokensOut: totalOut,
		ToolCalls: totalTools,
	}, nil
}

func (s *Service) resolveModel(ctx context.Context, req ChatRequest) (ModelProfile, error) {
	if req.Profile != nil {
		p := *req.Profile
		p.Provider = strings.ToLower(strings.TrimSpace(p.Provider))
		if p.Model == "" {
			return ModelProfile{}, errors.New("model profile requires model name")
		}
		return p, nil
	}

	models, err := LoadModels(ctx, s.store, s.keyRing)
	if err != nil {
		return ModelProfile{}, fmt.Errorf("load models: %w", err)
	}
	if len(models) == 0 {
		return ModelProfile{}, errors.New("no LLM model profiles configured")
	}

	target := strings.TrimSpace(req.ModelID)
	if target != "" {
		for _, m := range models {
			if m.ID == target || m.Name == target {
				return m, nil
			}
		}
		return ModelProfile{}, fmt.Errorf("model profile %q not found", target)
	}

	for _, m := range models {
		if m.IsDefault {
			return m, nil
		}
	}
	return models[0], nil
}

func (s *Service) ensureAssistantSession(ctx context.Context, sessionID string) (store.SessionRecord, error) {
	sess, err := s.store.GetSession(ctx, sessionID)
	if err == nil {
		return sess, nil
	}
	if !errors.Is(err, store.ErrNotFound) {
		return store.SessionRecord{}, fmt.Errorf("get assistant session: %w", err)
	}
	return s.store.UpsertSession(ctx, store.SessionRecord{
		ID:     sessionID,
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineGeneric,
		Title:  "Hub Assistant",
		Status: protocol.StatusIdle,
	})
}

func (s *Service) buildSystemPrompt(ctx context.Context, sessionID string) (string, error) {
	var sb strings.Builder
	if s.systemPrompt != "" {
		sb.WriteString(s.systemPrompt)
	} else {
		sb.WriteString("You are the AgentFleet Hub Assistant. Help operators inspect fleet nodes, sessions, transcripts, memories, and workflows accurately using your tools.")
	}

	globalMems, err := s.store.ListMemories(ctx, "global", "", "")
	if err != nil {
		return "", fmt.Errorf("load global memories: %w", err)
	}
	sessionMems, err := s.store.ListMemories(ctx, "session", sessionID, "")
	if err != nil {
		return "", fmt.Errorf("load session memories: %w", err)
	}

	seen := make(map[string]bool, len(globalMems)+len(sessionMems))
	var combined []store.MemoryRecord
	for _, m := range globalMems {
		if !seen[m.ID] {
			seen[m.ID] = true
			combined = append(combined, m)
		}
	}
	for _, m := range sessionMems {
		if !seen[m.ID] {
			seen[m.ID] = true
			combined = append(combined, m)
		}
	}

	if len(combined) > 0 {
		const (
			maxInjectedMemories    = 40
			maxInjectedMemoryBytes = 16 * 1024
		)
		sb.WriteString("\n\nPersistent Memories:")
		memBytes := 0
		for i, m := range combined {
			if i >= maxInjectedMemories || memBytes >= maxInjectedMemoryBytes {
				break
			}
			scopeLabel := m.Scope
			if m.ScopeID != "" {
				scopeLabel += ":" + m.ScopeID
			}
			entry := fmt.Sprintf("\n- [%s] %s: %s", scopeLabel, m.Key, m.Content)
			if remaining := maxInjectedMemoryBytes - memBytes; len(entry) > remaining {
				entry = entry[:remaining]
			}
			sb.WriteString(entry)
			memBytes += len(entry)
		}
	}

	if s.tools != nil && s.tools.mcp != nil {
		if connectors, err := s.tools.mcp.HealthyConnectors(ctx); err == nil && len(connectors) > 0 {
			sb.WriteString("\n\nHealthy External MCP Connectors (invoke via mcp_call):")
			for _, c := range connectors {
				if len(c.Tools) > 0 {
					sb.WriteString(fmt.Sprintf("\n- %s (id=%s): tools=[%s]", c.Name, c.ID, strings.Join(c.Tools, ", ")))
				} else {
					sb.WriteString(fmt.Sprintf("\n- %s (id=%s)", c.Name, c.ID))
				}
			}
		}
	}
	return sb.String(), nil
}

func buildInitialMessages(systemPrompt string, history []store.AssistantMessageRecord, userPrompt string) []chatMessage {
	msgs := make([]chatMessage, 0, len(history)+2)
	if strings.TrimSpace(systemPrompt) != "" {
		msgs = append(msgs, chatMessage{Role: "system", Content: systemPrompt})
	}
	for _, h := range history {
		role := strings.ToLower(strings.TrimSpace(h.Role))
		if role != "user" && role != "assistant" {
			continue
		}
		msgs = append(msgs, chatMessage{Role: role, Content: h.Content})
	}
	msgs = append(msgs, chatMessage{Role: "user", Content: userPrompt})
	return msgs
}

func (s *Service) streamTurn(
	ctx context.Context,
	profile ModelProfile,
	messages []chatMessage,
	tools []ToolDefinition,
	onDelta func(string),
	onThinking func(string),
) (llmTurnResponse, error) {
	switch strings.ToLower(strings.TrimSpace(profile.Provider)) {
	case ProviderOpenAI:
		return s.streamOpenAI(ctx, profile, messages, tools, onDelta, onThinking)
	case ProviderAnthropic:
		return s.streamAnthropic(ctx, profile, messages, tools, onDelta, onThinking)
	default:
		return llmTurnResponse{}, fmt.Errorf("unsupported LLM provider %q", profile.Provider)
	}
}

func (s *Service) streamOpenAI(
	ctx context.Context,
	profile ModelProfile,
	messages []chatMessage,
	tools []ToolDefinition,
	onDelta func(string),
	onThinking func(string),
) (llmTurnResponse, error) {
	endpoint := buildOpenAIEndpoint(profile.BaseURL)

	type openAIToolCall struct {
		ID       string `json:"id"`
		Type     string `json:"type"`
		Function struct {
			Name      string `json:"name"`
			Arguments string `json:"arguments"`
		} `json:"function"`
	}
	type openAIMessage struct {
		Role       string           `json:"role"`
		Content    any              `json:"content,omitempty"`
		ToolCalls  []openAIToolCall `json:"tool_calls,omitempty"`
		ToolCallID string           `json:"tool_call_id,omitempty"`
	}

	reqMsgs := make([]openAIMessage, 0, len(messages))
	for _, m := range messages {
		om := openAIMessage{Role: m.Role}
		switch m.Role {
		case "assistant":
			if m.Content != "" || len(m.ToolCalls) == 0 {
				om.Content = m.Content
			}
			for _, tc := range m.ToolCalls {
				otc := openAIToolCall{ID: tc.ID, Type: "function"}
				otc.Function.Name = tc.Name
				otc.Function.Arguments = tc.Arguments
				om.ToolCalls = append(om.ToolCalls, otc)
			}
		case "tool":
			om.Content = m.Content
			om.ToolCallID = m.ToolCallID
		default:
			om.Content = m.Content
		}
		reqMsgs = append(reqMsgs, om)
	}

	bodyMap := map[string]any{
		"model":          profile.Model,
		"messages":       reqMsgs,
		"stream":         true,
		"stream_options": map[string]any{"include_usage": true},
	}
	if profile.MaxTokens > 0 {
		bodyMap["max_tokens"] = profile.MaxTokens
	}
	if len(tools) > 0 {
		openAITools := make([]map[string]any, 0, len(tools))
		for _, t := range tools {
			openAITools = append(openAITools, map[string]any{
				"type": "function",
				"function": map[string]any{
					"name":        t.Name,
					"description": t.Description,
					"parameters":  t.Parameters,
				},
			})
		}
		bodyMap["tools"] = openAITools
	}

	headers := map[string]string{
		"Content-Type": "application/json",
		"Accept":       "text/event-stream",
	}
	if profile.APIKey != "" {
		headers["Authorization"] = "Bearer " + profile.APIKey
	}

	respBody, err := s.doSSEPost(ctx, endpoint, headers, bodyMap)
	if err != nil && shouldRetryWithoutStreamOptions(err) {
		delete(bodyMap, "stream_options")
		respBody, err = s.doSSEPost(ctx, endpoint, headers, bodyMap)
	}
	if err != nil {
		return llmTurnResponse{}, err
	}
	defer respBody.Close()

	var (
		contentBuf  strings.Builder
		thinkingBuf strings.Builder
		tcMap       = make(map[int]*toolCallBuilder)
		result      llmTurnResponse
	)

	err = consumeSSE(respBody, func(_ string, data string) (bool, error) {
		trimmed := strings.TrimSpace(data)
		if trimmed == "" {
			return false, nil
		}
		if trimmed == "[DONE]" {
			return true, nil
		}

		var chunk struct {
			Choices []struct {
				Delta struct {
					Content          string `json:"content"`
					ReasoningContent string `json:"reasoning_content"`
					ToolCalls        []struct {
						Index    *int   `json:"index"`
						ID       string `json:"id"`
						Type     string `json:"type"`
						Function struct {
							Name      string `json:"name"`
							Arguments string `json:"arguments"`
						} `json:"function"`
					} `json:"tool_calls"`
				} `json:"delta"`
			} `json:"choices"`
			Usage *struct {
				PromptTokens     int64 `json:"prompt_tokens"`
				CompletionTokens int64 `json:"completion_tokens"`
				InputTokens      int64 `json:"input_tokens"`
				OutputTokens     int64 `json:"output_tokens"`
			} `json:"usage"`
			Error *struct {
				Message string `json:"message"`
			} `json:"error"`
		}
		if err := json.Unmarshal([]byte(trimmed), &chunk); err != nil {
			return false, fmt.Errorf("parse openai sse chunk: %w", err)
		}
		if chunk.Error != nil && chunk.Error.Message != "" {
			return false, fmt.Errorf("openai stream error: %s", chunk.Error.Message)
		}

		if chunk.Usage != nil {
			inTok := chunk.Usage.PromptTokens
			if inTok == 0 {
				inTok = chunk.Usage.InputTokens
			}
			outTok := chunk.Usage.CompletionTokens
			if outTok == 0 {
				outTok = chunk.Usage.OutputTokens
			}
			if inTok > 0 {
				result.TokensIn = inTok
			}
			if outTok > 0 {
				result.TokensOut = outTok
			}
		}

		if len(chunk.Choices) > 0 {
			delta := chunk.Choices[0].Delta
			if delta.ReasoningContent != "" {
				thinkingBuf.WriteString(delta.ReasoningContent)
				if onThinking != nil {
					onThinking(delta.ReasoningContent)
				}
			}
			if delta.Content != "" {
				contentBuf.WriteString(delta.Content)
				if onDelta != nil {
					onDelta(delta.Content)
				}
			}
			for i, tcDelta := range delta.ToolCalls {
				idx := i
				if tcDelta.Index != nil {
					idx = *tcDelta.Index
				}
				b, ok := tcMap[idx]
				if !ok {
					b = &toolCallBuilder{}
					tcMap[idx] = b
				}
				if tcDelta.ID != "" {
					b.id = tcDelta.ID
				}
				if tcDelta.Function.Name != "" {
					b.name = tcDelta.Function.Name
				}
				if tcDelta.Function.Arguments != "" {
					b.args.WriteString(tcDelta.Function.Arguments)
				}
			}
		}
		return false, nil
	})
	if err != nil {
		return llmTurnResponse{}, err
	}

	result.Content = contentBuf.String()
	result.Thinking = thinkingBuf.String()
	result.ToolCalls = finalizeToolCalls(tcMap)
	return result, nil
}

func (s *Service) streamAnthropic(
	ctx context.Context,
	profile ModelProfile,
	messages []chatMessage,
	tools []ToolDefinition,
	onDelta func(string),
	onThinking func(string),
) (llmTurnResponse, error) {
	endpoint := buildAnthropicEndpoint(profile.BaseURL)

	var systemParts []string
	type anthropicMsg struct {
		Role    string `json:"role"`
		Content any    `json:"content"`
	}
	var reqMsgs []anthropicMsg

	flushToolResults := func(pending []map[string]any) {
		if len(pending) == 0 {
			return
		}
		reqMsgs = append(reqMsgs, anthropicMsg{
			Role:    "user",
			Content: pending,
		})
	}

	var pendingTools []map[string]any
	for _, m := range messages {
		if m.Role == "system" {
			if m.Content != "" {
				systemParts = append(systemParts, m.Content)
			}
			continue
		}
		if m.Role == "tool" {
			pendingTools = append(pendingTools, map[string]any{
				"type":        "tool_result",
				"tool_use_id": m.ToolCallID,
				"content":     m.Content,
			})
			continue
		}
		flushToolResults(pendingTools)
		pendingTools = nil

		if m.Role == "assistant" && len(m.ToolCalls) > 0 {
			var blocks []map[string]any
			if m.Content != "" {
				blocks = append(blocks, map[string]any{"type": "text", "text": m.Content})
			}
			for _, tc := range m.ToolCalls {
				blocks = append(blocks, map[string]any{
					"type":  "tool_use",
					"id":    tc.ID,
					"name":  tc.Name,
					"input": rawJSONObject(tc.Arguments),
				})
			}
			reqMsgs = append(reqMsgs, anthropicMsg{Role: "assistant", Content: blocks})
			continue
		}

		reqMsgs = append(reqMsgs, anthropicMsg{
			Role:    m.Role,
			Content: []map[string]any{{"type": "text", "text": m.Content}},
		})
	}
	flushToolResults(pendingTools)

	maxTokens := profile.MaxTokens
	if maxTokens <= 0 {
		maxTokens = defaultAnthropicMaxToks
	}

	bodyMap := map[string]any{
		"model":      profile.Model,
		"max_tokens": maxTokens,
		"messages":   reqMsgs,
		"stream":     true,
	}
	if len(systemParts) > 0 {
		bodyMap["system"] = strings.Join(systemParts, "\n\n")
	}
	if len(tools) > 0 {
		anthropicTools := make([]map[string]any, 0, len(tools))
		for _, t := range tools {
			anthropicTools = append(anthropicTools, map[string]any{
				"name":         t.Name,
				"description":  t.Description,
				"input_schema": t.Parameters,
			})
		}
		bodyMap["tools"] = anthropicTools
	}

	headers := map[string]string{
		"Content-Type":      "application/json",
		"Accept":            "text/event-stream",
		"anthropic-version": "2023-06-01",
	}
	if profile.APIKey != "" {
		headers["x-api-key"] = profile.APIKey
	}

	respBody, err := s.doSSEPost(ctx, endpoint, headers, bodyMap)
	if err != nil {
		return llmTurnResponse{}, err
	}
	defer respBody.Close()

	type blockState struct {
		kind     string
		toolID   string
		toolName string
		args     strings.Builder
		initArgs json.RawMessage
	}

	var (
		contentBuf  strings.Builder
		thinkingBuf strings.Builder
		blocks      = make(map[int]*blockState)
		result      llmTurnResponse
	)

	err = consumeSSE(respBody, func(eventName string, data string) (bool, error) {
		trimmed := strings.TrimSpace(data)
		if trimmed == "" {
			return false, nil
		}

		var env struct {
			Type    string `json:"type"`
			Index   int    `json:"index"`
			Message *struct {
				Usage *struct {
					InputTokens  int64 `json:"input_tokens"`
					OutputTokens int64 `json:"output_tokens"`
				} `json:"usage"`
			} `json:"message"`
			ContentBlock *struct {
				Type     string          `json:"type"`
				ID       string          `json:"id"`
				Name     string          `json:"name"`
				Text     string          `json:"text"`
				Thinking string          `json:"thinking"`
				Input    json.RawMessage `json:"input"`
			} `json:"content_block"`
			Delta *struct {
				Type        string `json:"type"`
				Text        string `json:"text"`
				Thinking    string `json:"thinking"`
				PartialJSON string `json:"partial_json"`
			} `json:"delta"`
			Usage *struct {
				InputTokens  int64 `json:"input_tokens"`
				OutputTokens int64 `json:"output_tokens"`
			} `json:"usage"`
			Error *struct {
				Type    string `json:"type"`
				Message string `json:"message"`
			} `json:"error"`
		}
		if err := json.Unmarshal([]byte(trimmed), &env); err != nil {
			return false, fmt.Errorf("parse anthropic sse event: %w", err)
		}

		evType := env.Type
		if evType == "" {
			evType = eventName
		}

		switch evType {
		case "error":
			if env.Error != nil {
				return false, fmt.Errorf("anthropic stream error (%s): %s", env.Error.Type, env.Error.Message)
			}
			return false, errors.New("anthropic stream error")

		case "message_start":
			if env.Message != nil && env.Message.Usage != nil {
				if env.Message.Usage.InputTokens > 0 {
					result.TokensIn = env.Message.Usage.InputTokens
				}
				if env.Message.Usage.OutputTokens > 0 {
					result.TokensOut = env.Message.Usage.OutputTokens
				}
			}

		case "content_block_start":
			if env.ContentBlock != nil {
				bs := &blockState{
					kind:     env.ContentBlock.Type,
					toolID:   env.ContentBlock.ID,
					toolName: env.ContentBlock.Name,
					initArgs: env.ContentBlock.Input,
				}
				blocks[env.Index] = bs
				if env.ContentBlock.Type == "text" && env.ContentBlock.Text != "" {
					contentBuf.WriteString(env.ContentBlock.Text)
					if onDelta != nil {
						onDelta(env.ContentBlock.Text)
					}
				}
				if env.ContentBlock.Type == "thinking" && env.ContentBlock.Thinking != "" {
					thinkingBuf.WriteString(env.ContentBlock.Thinking)
					if onThinking != nil {
						onThinking(env.ContentBlock.Thinking)
					}
				}
			}

		case "content_block_delta":
			if env.Delta != nil {
				switch env.Delta.Type {
				case "text_delta":
					if env.Delta.Text != "" {
						contentBuf.WriteString(env.Delta.Text)
						if onDelta != nil {
							onDelta(env.Delta.Text)
						}
					}
				case "thinking_delta":
					if env.Delta.Thinking != "" {
						thinkingBuf.WriteString(env.Delta.Thinking)
						if onThinking != nil {
							onThinking(env.Delta.Thinking)
						}
					}
				case "input_json_delta":
					if bs, ok := blocks[env.Index]; ok && env.Delta.PartialJSON != "" {
						bs.args.WriteString(env.Delta.PartialJSON)
					}
				}
			}

		case "message_delta":
			if env.Usage != nil {
				if env.Usage.InputTokens > 0 {
					result.TokensIn = env.Usage.InputTokens
				}
				if env.Usage.OutputTokens > 0 {
					result.TokensOut = env.Usage.OutputTokens
				}
			}

		case "message_stop":
			return true, nil
		}
		return false, nil
	})
	if err != nil {
		return llmTurnResponse{}, err
	}

	indices := make([]int, 0, len(blocks))
	for idx, bs := range blocks {
		if bs.kind == "tool_use" {
			indices = append(indices, idx)
		}
	}
	sort.Ints(indices)
	for _, idx := range indices {
		bs := blocks[idx]
		args := strings.TrimSpace(bs.args.String())
		if args == "" {
			initStr := strings.TrimSpace(string(bs.initArgs))
			if initStr != "" && initStr != "null" {
				args = initStr
			} else {
				args = "{}"
			}
		}
		id := bs.toolID
		if id == "" {
			id = uuid.NewString()
		}
		result.ToolCalls = append(result.ToolCalls, toolCall{
			ID:        id,
			Name:      bs.toolName,
			Arguments: args,
		})
	}

	result.Content = contentBuf.String()
	result.Thinking = thinkingBuf.String()
	return result, nil
}

func (s *Service) doSSEPost(ctx context.Context, endpoint string, headers map[string]string, payload any) (io.ReadCloser, error) {
	if strings.TrimSpace(endpoint) == "" {
		return nil, errors.New("model base_url must not be empty")
	}
	if err := ValidateModelBaseURL(endpoint); err != nil {
		return nil, err
	}
	rawBody, err := json.Marshal(payload)
	if err != nil {
		return nil, fmt.Errorf("marshal llm request: %w", err)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(rawBody))
	if err != nil {
		return nil, fmt.Errorf("create llm request: %w", err)
	}
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	resp, err := s.httpClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("execute llm request: %w", err)
	}
	if resp.StatusCode >= 400 {
		defer resp.Body.Close()
		errBody, _ := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
		return nil, fmt.Errorf("llm http %d: %s", resp.StatusCode, strings.TrimSpace(string(errBody)))
	}
	return resp.Body, nil
}

func shouldRetryWithoutStreamOptions(err error) bool {
	if err == nil {
		return false
	}
	msg := strings.ToLower(err.Error())
	if !strings.Contains(msg, "llm http 400:") && !strings.Contains(msg, "llm http 422:") {
		return false
	}
	return strings.Contains(msg, "stream_options") ||
		strings.Contains(msg, "unknown") ||
		strings.Contains(msg, "unrecognized") ||
		strings.Contains(msg, "extra_forbidden")
}

func consumeSSE(r io.Reader, handle func(eventName, data string) (done bool, err error)) error {
	const maxSSELineBytes = 2 << 20
	br := bufio.NewReaderSize(r, 64*1024)
	var (
		eventName string
		dataLines []string
	)

	dispatch := func() (bool, error) {
		if len(dataLines) == 0 {
			eventName = ""
			return false, nil
		}
		data := strings.Join(dataLines, "\n")
		ev := eventName
		eventName = ""
		dataLines = dataLines[:0]
		return handle(ev, data)
	}

	readBoundedLine := func() (string, error) {
		var buf strings.Builder
		for {
			fragment, err := br.ReadSlice('\n')
			if errors.Is(err, bufio.ErrBufferFull) {
				if buf.Len()+len(fragment) > maxSSELineBytes {
					return "", fmt.Errorf("sse line exceeds %d bytes", maxSSELineBytes)
				}
				buf.Write(fragment)
				continue
			}
			if buf.Len()+len(fragment) > maxSSELineBytes {
				return "", fmt.Errorf("sse line exceeds %d bytes", maxSSELineBytes)
			}
			buf.Write(fragment)
			return buf.String(), err
		}
	}

	for {
		line, err := readBoundedLine()
		if err != nil && !errors.Is(err, io.EOF) {
			return fmt.Errorf("read sse stream: %w", err)
		}
		trimmed := strings.TrimRight(line, "\r\n")

		if trimmed == "" {
			done, herr := dispatch()
			if herr != nil {
				return herr
			}
			if done {
				return nil
			}
		} else if !strings.HasPrefix(trimmed, ":") {
			if strings.HasPrefix(trimmed, "event:") {
				val := strings.TrimPrefix(trimmed, "event:")
				eventName = strings.TrimSpace(val)
			} else if strings.HasPrefix(trimmed, "data:") {
				val := strings.TrimPrefix(trimmed, "data:")
				val = strings.TrimPrefix(val, " ")
				dataLines = append(dataLines, val)
			}
		}

		if errors.Is(err, io.EOF) {
			if _, herr := dispatch(); herr != nil {
				return herr
			}
			return nil
		}
	}
}

type toolCallBuilder struct {
	id   string
	name string
	args strings.Builder
}

func finalizeToolCalls(m map[int]*toolCallBuilder) []toolCall {
	if len(m) == 0 {
		return nil
	}
	keys := make([]int, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Ints(keys)

	out := make([]toolCall, 0, len(keys))
	for _, k := range keys {
		b := m[k]
		id := b.id
		if id == "" {
			id = uuid.NewString()
		}
		args := strings.TrimSpace(b.args.String())
		if args == "" {
			args = "{}"
		}
		out = append(out, toolCall{
			ID:        id,
			Name:      b.name,
			Arguments: args,
		})
	}
	return out
}

func buildOpenAIEndpoint(baseURL string) string {
	base := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if base == "" {
		base = "https://api.openai.com"
	}
	if strings.HasSuffix(base, "/chat/completions") {
		return base
	}
	if strings.HasSuffix(base, "/v1") {
		return base + "/chat/completions"
	}
	return base + "/v1/chat/completions"
}

func buildAnthropicEndpoint(baseURL string) string {
	base := strings.TrimRight(strings.TrimSpace(baseURL), "/")
	if base == "" {
		base = "https://api.anthropic.com"
	}
	if strings.HasSuffix(base, "/messages") {
		return base
	}
	if strings.HasSuffix(base, "/v1") {
		return base + "/messages"
	}
	return base + "/v1/messages"
}

func rawJSONObject(raw string) json.RawMessage {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return json.RawMessage(`{}`)
	}
	var obj map[string]any
	if err := json.Unmarshal([]byte(trimmed), &obj); err == nil && obj != nil {
		return json.RawMessage(trimmed)
	}
	return json.RawMessage(`{}`)
}

func rawOrString(s string) any {
	trimmed := strings.TrimSpace(s)
	if trimmed != "" && json.Valid([]byte(trimmed)) {
		return json.RawMessage(trimmed)
	}
	return s
}
