package agents

import "encoding/json"

// ACP wire DTOs are node-private. No raw frame is a browser event.
type acpInitializeResult struct {
	ProtocolVersion int `json:"protocolVersion"`
	AgentInfo       struct {
		Version string `json:"version"`
	} `json:"agentInfo"`
	AgentCapabilities struct {
		SessionCapabilities struct {
			Resume json.RawMessage `json:"resume"`
		} `json:"sessionCapabilities"`
	} `json:"agentCapabilities"`
}
type acpSessionSetup struct {
	SessionID string `json:"sessionId"`
	Models    struct {
		Current   string `json:"currentModelId"`
		Available []struct {
			ID string `json:"modelId"`
		} `json:"availableModels"`
	} `json:"models"`
	Modes struct {
		Current   string `json:"currentModeId"`
		Available []struct {
			ID string `json:"id"`
		} `json:"availableModes"`
	} `json:"modes"`
	ConfigOptions []struct {
		ID       string `json:"id"`
		Category string `json:"category"`
		Type     string `json:"type"`
		Current  string `json:"currentValue"`
		Options  []struct {
			Value string `json:"value"`
		} `json:"options"`
	} `json:"configOptions"`
}
