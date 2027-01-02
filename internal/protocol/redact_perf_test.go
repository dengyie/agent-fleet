package protocol

import (
	"fmt"
	"regexp"
	"strings"
	"testing"
)

func referenceRedactText(input string) string {
	if input == "" {
		return ""
	}
	out := input
	for i, re := range secretPatterns {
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

func TestRedactTextEquivalenceWithReference(t *testing.T) {
	// Keep regexp import sanity if needed
	_ = regexp.Compile

	cases := []string{
		"",
		"normal conversation output without any secrets at all",
		"path/to/file.go:42:10 error: undefined variable foo = bar",
		"-----BEGIN RSA " + "PRIVATE KEY-----\nMIIE" + "pAIBAAKCAQEA\n-----END RSA " + "PRIVATE KEY-----",
		"key=sk-" + "proj-" + strings.Repeat("12ab", 6),
		"sk-" + "ant-api03-" + strings.Repeat("cd34", 6),
		"AI" + "za" + strings.Repeat("0", 35),
		"af_" + strings.Repeat("01ab", 8),
		"gh" + "p_" + strings.Repeat("a", 20),
		"github_" + "pat_" + strings.Repeat("b", 20),
		"xo" + "xb-" + "1234567890-abcdef",
		"AK" + "IA" + "IOSFODNN7EXAMPLE",
		"AS" + "IA" + "IOSFODNN7EXAMPLE",
		"ey" + "JhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
		"Authorization: bEaReR " + "AbCdEf123456+/",
		"Cookie: AF_SESSION=" + "supersecretvalue; path=/",
		"postgres://alice:" + "s3cr3tp4ss@db.internal:5432/app",
		"HTTP://user:" + "pass@example.com/path",
		"MY_API_KEY=" + "abcdef123456",
		"password: " + "verysecretvalue",
		"auth_token=" + "xyz123456",
		"secret_key=" + "topsecret",
		"private_key=" + "abcdef123456",
		"mixed: sk-" + strings.Repeat("9", 16) + " and bearer tok123 and password=" + "mysecret!",
	}
	for i, input := range cases {
		got := RedactText(input)
		want := referenceRedactText(input)
		if got != want {
			t.Fatalf("case %d mismatch:\n input=%q\n   got=%q\n  want=%q", i, input, got, want)
		}
	}
}

func BenchmarkRedactTextNoSecrets(b *testing.B) {
	sample := strings.Repeat("The agent ran go test ./... across 26 packages and reported all passing checks without errors. ", 8)
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = RedactText(sample)
	}
}

func BenchmarkRedactTextWithSecrets(b *testing.B) {
	sample := fmt.Sprintf("Authorization: Bearer tok123456 key=sk-proj-%s url=postgres://u:p@host/db", strings.Repeat("a", 24))
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = RedactText(sample)
	}
}
