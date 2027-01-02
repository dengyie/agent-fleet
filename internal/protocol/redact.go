package protocol

import (
	"encoding/json"
	"regexp"
	"strings"
)

const redactedMarker = "[REDACTED]"

var secretPatterns = []*regexp.Regexp{
	// Private key PEM blocks
	regexp.MustCompile(`(?s)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----`),
	// OpenAI / Anthropic / Stripe-like sk- keys
	regexp.MustCompile(`\bsk-(?:proj-|ant-[a-zA-Z0-9_-]+-)?[A-Za-z0-9_-]{16,}\b`),
	// Google / Gemini API keys
	regexp.MustCompile(`\bAIza[0-9A-Za-z_-]{35}\b`),
	// AgentFleet API keys
	regexp.MustCompile(`\baf_[A-Za-z0-9_-]{16,}\b`),
	// GitHub tokens
	regexp.MustCompile(`\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b`),
	regexp.MustCompile(`\bgithub_pat_[A-Za-z0-9_]{20,}\b`),
	// Slack tokens
	regexp.MustCompile(`\bxox[baprs]-[A-Za-z0-9-]{10,}\b`),
	// AWS Access Key IDs
	regexp.MustCompile(`\b(?:AKIA|ASIA)[0-9A-Z]{16}\b`),
	// JWTs
	regexp.MustCompile(`\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b`),
	// Bearer tokens
	regexp.MustCompile(`(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*`),
	// AgentFleet session cookie value
	regexp.MustCompile(`(?i)(af_session=)[^;\s"']+`),
	// URL embedded user:pass@ credentials
	regexp.MustCompile(`(?i)((?:https?|wss?|socks5h?|postgres|mysql|redis|amqp)://[^/\s:@]+:)[^/\s@]+(@)`),
	// Env-style API_KEY / TOKEN / SECRET assignments
	regexp.MustCompile(`(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|AUTH_TOKEN|INGEST_TOKEN|PASSWORD|PRIVATE_KEY|SECRET)\s*[=:]\s*)([^\s"',;}{]{6,})`),
}

func containsASCIIFold(s, lowerSub string) bool {
	n := len(lowerSub)
	if n == 0 {
		return true
	}
	if len(s) < n {
		return false
	}
	first := lowerSub[0]
	for i := 0; i <= len(s)-n; i++ {
		c := s[i]
		if c >= 'A' && c <= 'Z' {
			c += 'a' - 'A'
		}
		if c != first {
			continue
		}
		match := true
		for j := 1; j < n; j++ {
			cj := s[i+j]
			if cj >= 'A' && cj <= 'Z' {
				cj += 'a' - 'A'
			}
			if cj != lowerSub[j] {
				match = false
				break
			}
		}
		if match {
			return true
		}
	}
	return false
}

func maybeHasSecretPattern(idx int, s string) bool {
	switch idx {
	case 0:
		return strings.Contains(s, "PRIVATE KEY")
	case 1:
		return strings.Contains(s, "sk-")
	case 2:
		return strings.Contains(s, "AIza")
	case 3:
		return strings.Contains(s, "af_")
	case 4:
		return strings.Contains(s, "gh")
	case 5:
		return strings.Contains(s, "github_pat_")
	case 6:
		return strings.Contains(s, "xox")
	case 7:
		return strings.Contains(s, "AKIA") || strings.Contains(s, "ASIA")
	case 8:
		return strings.Contains(s, "eyJ")
	case 9:
		return containsASCIIFold(s, "bearer")
	case 10:
		return containsASCIIFold(s, "af_session=")
	case 11:
		return strings.Contains(s, "://") && strings.IndexByte(s, '@') >= 0
	case 12:
		if strings.IndexByte(s, '=') < 0 && strings.IndexByte(s, ':') < 0 {
			return false
		}
		return containsASCIIFold(s, "secret") ||
			containsASCIIFold(s, "token") ||
			containsASCIIFold(s, "api_key") ||
			containsASCIIFold(s, "password") ||
			containsASCIIFold(s, "private_key")
	default:
		return true
	}
}

func RedactText(input string) string {
	if input == "" {
		return ""
	}
	out := input
	for i, re := range secretPatterns {
		if !maybeHasSecretPattern(i, out) {
			continue
		}
		switch i {
		case len(secretPatterns) - 1, len(secretPatterns) - 3:
			out = re.ReplaceAllString(out, "${1}"+redactedMarker)
		case len(secretPatterns) - 2:
			out = re.ReplaceAllString(out, "${1}"+redactedMarker+"${2}")
		default:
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
		encoded, merr := json.Marshal(RedactText(string(raw)))
		if merr != nil {
			return json.RawMessage(`"` + redactedMarker + `"`)
		}
		return encoded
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
