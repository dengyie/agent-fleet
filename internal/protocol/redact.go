package protocol

import (
	"encoding/json"
	"regexp"
)

const redactedMarker = "[REDACTED]"

var secretPatterns = []*regexp.Regexp{
	// Private key PEM blocks
	regexp.MustCompile(`(?s)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----`),
	// OpenAI / Anthropic / Stripe-like sk- keys
	regexp.MustCompile(`\bsk-(?:proj-|ant-[a-zA-Z0-9_-]+-)?[A-Za-z0-9_-]{16,}\b`),
	// GitHub tokens
	regexp.MustCompile(`\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b`),
	regexp.MustCompile(`\bgithub_pat_[A-Za-z0-9_]{20,}\b`),
	// AWS Access Key IDs
	regexp.MustCompile(`\b(?:AKIA|ASIA)[0-9A-Z]{16}\b`),
	// Bearer tokens
	regexp.MustCompile(`(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*`),
	// Env-style API_KEY / TOKEN / SECRET assignments
	regexp.MustCompile(`(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|AUTH_TOKEN|INGEST_TOKEN|PASSWORD|PRIVATE_KEY|SECRET)\s*[=:]\s*)([^\s"',;}{]{6,})`),
}

func RedactText(input string) string {
	if input == "" {
		return ""
	}
	out := input
	for i, re := range secretPatterns {
		if i == len(secretPatterns)-1 {
			out = re.ReplaceAllString(out, "${1}"+redactedMarker)
		} else {
			out = re.ReplaceAllString(out, redactedMarker)
		}
	}
	return out
}

func RedactJSON(raw json.RawMessage) json.RawMessage {
	if len(raw) == 0 {
		return raw
	}
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		return json.RawMessage(`"` + RedactText(string(raw)) + `"`)
	}
	cleaned := redactValue(v)
	b, err := json.Marshal(cleaned)
	if err != nil {
		return raw
	}
	return b
}

func redactValue(v any) any {
	switch x := v.(type) {
	case string:
		return RedactText(x)
	case []any:
		out := make([]any, len(x))
		for i, item := range x {
			out[i] = redactValue(item)
		}
		return out
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, val := range x {
			out[k] = redactValue(val)
		}
		return out
	default:
		return v
	}
}
