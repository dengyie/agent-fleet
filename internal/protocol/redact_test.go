package protocol

import (
	"encoding/json"
	"strings"
	"testing"
)

func TestRedactTextExtendedSecrets(t *testing.T) {
	fakeGoogleKey := "AIza" + "SyA" + strings.Repeat("1234567890", 3) + "12"
	fakeAFKey := "af" + "_0123456789abcdef01234567"
	fakeSlack := strings.Join([]string{"xoxb", "1234567890", "abcdef"}, "-")
	fakeJWT := strings.Join([]string{"eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxMjM0NTY3ODkwIn0", "abc123def456ghi789"}, ".")
	fakeURL := "postgres://" + "admin" + ":" + "supersecretpw" + "@db.example.com:5432/app"
	samples := []struct {
		name   string
		input  string
		secret string
	}{
		{"google_api_key", "key=" + fakeGoogleKey, fakeGoogleKey},
		{"agent_fleet_key", "token " + fakeAFKey, fakeAFKey},
		{"slack_token", fakeSlack, fakeSlack},
		{"jwt", fakeJWT, fakeJWT},
		{"session_cookie", "Cookie: af_session=super-secret-cookie-val; theme=dark", "super-secret-cookie-val"},
		{"url_creds", fakeURL, "supersecretpw"},
	}

	for _, tc := range samples {
		t.Run(tc.name, func(t *testing.T) {
			out := RedactText(tc.input)
			if strings.Contains(out, tc.secret) {
				t.Fatalf("secret leaked in redacted output: %q -> %q", tc.input, out)
			}
			if !strings.Contains(out, redactedMarker) {
				t.Fatalf("expected %s in output: %q", redactedMarker, out)
			}
		})
	}
}

func TestRedactJSONInvalidInputProducesValidJSON(t *testing.T) {
	fakeAFKey := "af" + "_0123456789abcdef01234567"
	raw := json.RawMessage("not-json \"quoted\" \n " + fakeAFKey)
	out := RedactJSON(raw)
	var decoded string
	if err := json.Unmarshal(out, &decoded); err != nil {
		t.Fatalf("expected valid JSON string fallback, got %q err=%v", string(out), err)
	}
	if strings.Contains(decoded, fakeAFKey) {
		t.Fatalf("secret leaked in fallback JSON: %q", decoded)
	}
}
