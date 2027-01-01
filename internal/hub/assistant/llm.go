package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"net/url"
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
