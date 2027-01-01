package assistant

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sort"
	"strings"

	"github.com/google/uuid"
)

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
