package agents

import (
	"encoding/json"
	"fmt"
)

// ACP wire DTOs are node-private. No raw frame is ever emitted directly to the browser.

// acpRPCError captures structured JSON-RPC 2.0 error responses returned by an ACP peer.
type acpRPCError struct {
	Method  string
	Code    int             `json:"code"`
	Message string          `json:"message"`
	Data    json.RawMessage `json:"data,omitempty"`
}

func (e *acpRPCError) Error() string {
	if e == nil {
		return "agy_acp_remote_error"
	}
	if e.Method != "" {
		return fmt.Sprintf("agy_acp_remote_error(%s code=%d): %s", e.Method, e.Code, e.Message)
	}
	return fmt.Sprintf("agy_acp_remote_error(code=%d): %s", e.Code, e.Message)
}

type acpInitializeResult struct {
	ProtocolVersion   int                  `json:"protocolVersion"`
	AgentInfo         acpAgentInfo         `json:"agentInfo"`
	AgentCapabilities acpAgentCapabilities `json:"agentCapabilities"`
	AuthMethods       []acpAuthMethod      `json:"authMethods,omitempty"`
}

type acpAgentInfo struct {
	Name    string `json:"name,omitempty"`
	Title   string `json:"title,omitempty"`
	Version string `json:"version,omitempty"`
}

type acpAuthMethod struct {
	ID          string `json:"id"`
	Name        string `json:"name,omitempty"`
	Description string `json:"description,omitempty"`
}

type acpAgentCapabilities struct {
	LoadSession        bool `json:"loadSession,omitempty"`
	PromptCapabilities struct {
		Image           bool `json:"image,omitempty"`
		Audio           bool `json:"audio,omitempty"`
		EmbeddedContext bool `json:"embeddedContext,omitempty"`
	} `json:"promptCapabilities,omitempty"`
	SessionCapabilities struct {
		List   json.RawMessage `json:"list,omitempty"`
		Resume json.RawMessage `json:"resume,omitempty"`
	} `json:"sessionCapabilities,omitempty"`
	Auth struct {
		Logout json.RawMessage `json:"logout,omitempty"`
	} `json:"auth,omitempty"`
	Meta map[string]any `json:"_meta,omitempty"`
}

type acpSessionSetup struct {
	SessionID string `json:"sessionId"`
	Models    struct {
		Current   string `json:"currentModelId"`
		Available []struct {
			ID   string `json:"modelId"`
			Name string `json:"name,omitempty"`
		} `json:"availableModels"`
	} `json:"models"`
	Modes struct {
		Current   string `json:"currentModeId"`
		Available []struct {
			ID   string `json:"id"`
			Name string `json:"name,omitempty"`
		} `json:"availableModes"`
	} `json:"modes"`
	ConfigOptions []acpConfigOption `json:"configOptions,omitempty"`
}

type acpConfigOption struct {
	ID           string            `json:"id"`
	Name         string            `json:"name,omitempty"`
	Category     string            `json:"category,omitempty"`
	Type         string            `json:"type,omitempty"`
	CurrentValue string            `json:"currentValue,omitempty"`
	Options      []json.RawMessage `json:"options,omitempty"`
}

type acpSelectChoice struct {
	Value string `json:"value"`
	Name  string `json:"name,omitempty"`
}

// flattenACPConfigOptions extracts flat select options even when grouped under {options: [...]}.
func flattenACPConfigOptions(opt acpConfigOption) []acpSelectChoice {
	if opt.Type != "" && opt.Type != "select" {
		return nil
	}
	var out []acpSelectChoice
	for _, raw := range opt.Options {
		var single acpSelectChoice
		if json.Unmarshal(raw, &single) == nil && single.Value != "" {
			out = append(out, single)
			continue
		}
		var group struct {
			Options []acpSelectChoice `json:"options"`
		}
		if json.Unmarshal(raw, &group) == nil {
			for _, c := range group.Options {
				if c.Value != "" {
					out = append(out, c)
				}
			}
		}
	}
	return out
}

type acpPermissionOption struct {
	OptionID string         `json:"optionId"`
	Name     string         `json:"name"`
	Kind     string         `json:"kind,omitempty"`
	Meta     map[string]any `json:"_meta,omitempty"`
}

type acpToolLocation struct {
	Path string `json:"path"`
	Line *int   `json:"line,omitempty"`
}

type acpPermissionToolCall struct {
	ToolCallID string            `json:"toolCallId,omitempty"`
	Title      string            `json:"title,omitempty"`
	Kind       string            `json:"kind,omitempty"`
	Status     string            `json:"status,omitempty"`
	Locations  []acpToolLocation `json:"locations,omitempty"`
	RawInput   json.RawMessage   `json:"rawInput,omitempty"`
	RawOutput  json.RawMessage   `json:"rawOutput,omitempty"`
	Meta       map[string]any    `json:"_meta,omitempty"`
}

type acpRequestPermissionParams struct {
	SessionID string                `json:"sessionId"`
	ToolCall  acpPermissionToolCall `json:"toolCall"`
	Options   []acpPermissionOption `json:"options"`
	Subject   *struct {
		Type    string `json:"type,omitempty"`
		Command string `json:"command,omitempty"`
	} `json:"subject,omitempty"`
}

type acpReadTextFileParams struct {
	SessionID string `json:"sessionId,omitempty"`
	Path      string `json:"path"`
	Line      *int   `json:"line,omitempty"`
	Limit     *int   `json:"limit,omitempty"`
}

type acpElicitationParams struct {
	SessionID       string         `json:"sessionId,omitempty"`
	Mode            string         `json:"mode,omitempty"`
	Message         string         `json:"message,omitempty"`
	RequestedSchema map[string]any `json:"requestedSchema,omitempty"`
}

type acpSessionUpdateParams struct {
	SessionID string          `json:"sessionId"`
	Update    json.RawMessage `json:"update"`
}

type acpSessionUpdate struct {
	Kind           string            `json:"sessionUpdate"`
	Content        json.RawMessage   `json:"content,omitempty"`
	CallID         string            `json:"toolCallId,omitempty"`
	Title          string            `json:"title,omitempty"`
	ToolKind       string            `json:"kind,omitempty"`
	Status         string            `json:"status,omitempty"`
	Locations      []acpToolLocation `json:"locations,omitempty"`
	RawInput       json.RawMessage   `json:"rawInput,omitempty"`
	RawOutput      json.RawMessage   `json:"rawOutput,omitempty"`
	Entries        json.RawMessage   `json:"entries,omitempty"`
	ConfigOptions  []acpConfigOption `json:"configOptions,omitempty"`
	CurrentModeID  string            `json:"currentModeId,omitempty"`
	Meta           map[string]any    `json:"_meta,omitempty"`
	Usage          json.RawMessage   `json:"usage,omitempty"`
	Cost           json.RawMessage   `json:"cost,omitempty"`
	Used           *int64            `json:"used,omitempty"`
	Size           *int64            `json:"size,omitempty"`
	InputTokens    *int64            `json:"inputTokens,omitempty"`
	OutputTokens   *int64            `json:"outputTokens,omitempty"`
	PromptTokens   *int64            `json:"promptTokens,omitempty"`
	ResponseTokens *int64            `json:"responseTokens,omitempty"`
}
