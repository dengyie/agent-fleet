package assistant

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/google/uuid"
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
