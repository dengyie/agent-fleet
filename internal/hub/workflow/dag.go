package workflow

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func buildJobAndSteps(req CreateJobRequest) (store.JobRecord, []store.JobStepRecord, error) {
	kind := strings.ToLower(strings.TrimSpace(req.Kind))
	if kind == "" {
		kind = KindTask
	}

	title := strings.TrimSpace(req.Title)
	if title == "" {
		switch {
		case strings.TrimSpace(req.Preset) != "":
			title = strings.TrimSpace(req.Preset)
		case strings.TrimSpace(req.Prompt) != "":
			title = "Task"
		default:
			title = "Workflow Job"
		}
	}

	var (
		steps   []store.JobStepRecord
		payload []byte
		err     error
	)

	switch kind {
	case KindTask:
		steps = []store.JobStepRecord{
			{
				StepIndex: 0,
				StepKey:   "run",
				Name:      "Run",
				NodeID:    req.NodeID,
				Engine:    req.Engine,
				Project:   req.Project,
				Prompt:    req.Prompt,
			},
		}
	case KindPreset:
		preset := strings.ToLower(strings.TrimSpace(req.Preset))
		if preset == "" {
			return store.JobRecord{}, nil, errors.New("preset is required when kind is \"preset\"")
		}
		if preset != PresetDevReviewTestAccept {
			return store.JobRecord{}, nil, fmt.Errorf("unsupported workflow preset %q", req.Preset)
		}
		steps = buildDevReviewTestAcceptSteps(req)
		payload, _ = json.Marshal(map[string]string{"preset": preset})
	case KindDAG:
		steps, err = buildValidatedDAGSteps(req)
		if err != nil {
			return store.JobRecord{}, nil, err
		}
	default:
		return store.JobRecord{}, nil, fmt.Errorf("unsupported job kind %q", req.Kind)
	}

	job := store.JobRecord{
		Title:           title,
		Kind:            kind,
		Status:          "pending",
		ExecutionState:  "pending",
		ValidationState: "pending",
		AcceptanceState: "pending",
		NodeID:          req.NodeID,
		PayloadJSON:     payload,
		CreatedBy:       req.CreatedBy,
	}
	return job, steps, nil
}

func buildDevReviewTestAcceptSteps(req CreateJobRequest) []store.JobStepRecord {
	basePrompt := strings.TrimSpace(req.Prompt)
	devPrompt := "Implement the requested task."
	reviewPrompt := "Review the changes produced in the dev step for correctness, edge cases, and code quality."
	testPrompt := "Run tests and validate all requirements for the changes."
	if basePrompt != "" {
		devPrompt = basePrompt
		reviewPrompt = "Review the implementation for: " + basePrompt
		testPrompt = "Test and validate the implementation for: " + basePrompt
	}

	return []store.JobStepRecord{
		{
			StepIndex: 0,
			StepKey:   "dev",
			Name:      "Develop",
			NodeID:    req.NodeID,
			Engine:    req.Engine,
			Project:   req.Project,
			Prompt:    devPrompt,
		},
		{
			StepIndex: 1,
			StepKey:   "review",
			Name:      "Review",
			NodeID:    req.NodeID,
			Engine:    req.Engine,
			Project:   req.Project,
			Prompt:    reviewPrompt,
			DependsOn: []string{"dev"},
		},
		{
			StepIndex: 2,
			StepKey:   "test",
			Name:      "Test",
			NodeID:    req.NodeID,
			Engine:    req.Engine,
			Project:   req.Project,
			Prompt:    testPrompt,
			DependsOn: []string{"review"},
		},
	}
}

// buildValidatedDAGSteps validates step keys, dependency references, and performs cycle detection via Kahn's algorithm.
func buildValidatedDAGSteps(req CreateJobRequest) ([]store.JobStepRecord, error) {
	if len(req.Steps) == 0 {
		return nil, errors.New("dag job must contain at least one step")
	}

	specsByKey := make(map[string]StepSpec, len(req.Steps))
	orderedKeys := make([]string, 0, len(req.Steps))

	for i, sp := range req.Steps {
		key := strings.TrimSpace(sp.StepKey)
		if key == "" {
			return nil, fmt.Errorf("step at index %d has empty step_key", i)
		}
		if _, exists := specsByKey[key]; exists {
			return nil, fmt.Errorf("duplicate step_key %q", key)
		}
		sp.StepKey = key
		if strings.TrimSpace(sp.Name) == "" {
			sp.Name = key
		}
		if sp.NodeID == "" {
			sp.NodeID = req.NodeID
		}
		if sp.Engine == "" {
			sp.Engine = req.Engine
		}
		if sp.Project == "" {
			sp.Project = req.Project
		}
		specsByKey[key] = sp
		orderedKeys = append(orderedKeys, key)
	}

	inDegree := make(map[string]int, len(orderedKeys))
	dependents := make(map[string][]string, len(orderedKeys))
	cleanDeps := make(map[string][]string, len(orderedKeys))

	for _, key := range orderedKeys {
		sp := specsByKey[key]
		seenDeps := make(map[string]struct{}, len(sp.DependsOn))
		var deps []string
		for _, rawDep := range sp.DependsOn {
			dep := strings.TrimSpace(rawDep)
			if dep == "" {
				return nil, fmt.Errorf("step %q contains an empty dependency key", key)
			}
			if dep == key {
				return nil, fmt.Errorf("workflow DAG contains a cycle: step %q depends on itself", key)
			}
			if _, exists := specsByKey[dep]; !exists {
				return nil, fmt.Errorf("step %q depends on unknown step %q", key, dep)
			}
			if _, dup := seenDeps[dep]; dup {
				continue
			}
			seenDeps[dep] = struct{}{}
			deps = append(deps, dep)
			inDegree[key]++
			dependents[dep] = append(dependents[dep], key)
		}
		cleanDeps[key] = deps
	}

	// Kahn's topological sort algorithm.
	queue := make([]string, 0, len(orderedKeys))
	for _, key := range orderedKeys {
		if inDegree[key] == 0 {
			queue = append(queue, key)
		}
	}

	sortedKeys := make([]string, 0, len(orderedKeys))
	for len(queue) > 0 {
		cur := queue[0]
		queue = queue[1:]
		sortedKeys = append(sortedKeys, cur)

		for _, next := range dependents[cur] {
			inDegree[next]--
			if inDegree[next] == 0 {
				queue = append(queue, next)
			}
		}
	}

	if len(sortedKeys) != len(orderedKeys) {
		return nil, errors.New("workflow DAG contains a cycle")
	}

	steps := make([]store.JobStepRecord, len(sortedKeys))
	for idx, key := range sortedKeys {
		sp := specsByKey[key]
		steps[idx] = store.JobStepRecord{
			StepIndex: idx,
			StepKey:   sp.StepKey,
			Name:      sp.Name,
			NodeID:    sp.NodeID,
			Engine:    sp.Engine,
			Project:   sp.Project,
			Prompt:    sp.Prompt,
			DependsOn: cleanDeps[key],
		}
	}
	return steps, nil
}

func dependenciesSucceeded(deps []string, stepsByKey map[string]store.JobStepRecord) bool {
	for _, depKey := range deps {
		dep, ok := stepsByKey[depKey]
		if !ok || dep.Status != "succeeded" {
			return false
		}
	}
	return true
}

func allStepsSucceeded(steps []store.JobStepRecord) bool {
	if len(steps) == 0 {
		return false
	}
	for _, st := range steps {
		if st.Status != "succeeded" {
			return false
		}
	}
	return true
}

func isValidationStep(step store.JobStepRecord) bool {
	key := strings.ToLower(strings.TrimSpace(step.StepKey))
	return key == "test" || key == "validate" ||
		strings.HasPrefix(key, "test_") || strings.HasPrefix(key, "test-") ||
		strings.HasPrefix(key, "validate_") || strings.HasPrefix(key, "validate-")
}

func hasValidationStep(steps []store.JobStepRecord) bool {
	for _, st := range steps {
		if isValidationStep(st) {
			return true
		}
	}
	return false
}

func isSucceededStatus(status string) bool {
	switch strings.ToLower(strings.TrimSpace(status)) {
	case "succeeded", "completed":
		return true
	default:
		return false
	}
}

func isTerminalJobStatus(status string) bool {
	switch status {
	case "failed", "cancelled", "completed", "rejected":
		return true
	default:
		return false
	}
}

func isTerminalStepStatus(status string) bool {
	switch status {
	case "succeeded", "failed", "cancelled", "skipped":
		return true
	default:
		return false
	}
}

type stepOutputEnvelope struct {
	Summary      string   `json:"summary"`
	Message      string   `json:"message"`
	Result       string   `json:"result"`
	Error        string   `json:"error"`
	ArtifactIDs  []string `json:"artifact_ids"`
	ArtifactID   string   `json:"artifact_id"`
	Model        string   `json:"model"`
	Provider     string   `json:"provider"`
	InputTokens  int64    `json:"input_tokens"`
	OutputTokens int64    `json:"output_tokens"`
	TokensIn     int64    `json:"tokens_in"`
	TokensOut    int64    `json:"tokens_out"`
	TotalTokens  int64    `json:"total_tokens"`
	CostUSD      float64  `json:"cost_usd"`
	Usage        *struct {
		Model        string  `json:"model"`
		Provider     string  `json:"provider"`
		InputTokens  int64   `json:"input_tokens"`
		OutputTokens int64   `json:"output_tokens"`
		TokensIn     int64   `json:"tokens_in"`
		TokensOut    int64   `json:"tokens_out"`
		TotalTokens  int64   `json:"total_tokens"`
		CostUSD      float64 `json:"cost_usd"`
	} `json:"usage"`
	Artifacts []struct {
		ID string `json:"id"`
	} `json:"artifacts"`
}

func (e *Engine) recordStepUsage(ctx context.Context, job store.JobRecord, step store.JobStepRecord, raw json.RawMessage) {
	if e.db == nil || len(raw) == 0 {
		return
	}
	var env stepOutputEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return
	}
	tokensIn := env.InputTokens
	if tokensIn == 0 {
		tokensIn = env.TokensIn
	}
	tokensOut := env.OutputTokens
	if tokensOut == 0 {
		tokensOut = env.TokensOut
	}
	totalTokens := env.TotalTokens
	costUSD := env.CostUSD
	model := strings.TrimSpace(env.Model)
	provider := strings.TrimSpace(env.Provider)
	if env.Usage != nil {
		if tokensIn == 0 {
			tokensIn = env.Usage.InputTokens
			if tokensIn == 0 {
				tokensIn = env.Usage.TokensIn
			}
		}
		if tokensOut == 0 {
			tokensOut = env.Usage.OutputTokens
			if tokensOut == 0 {
				tokensOut = env.Usage.TokensOut
			}
		}
		if totalTokens == 0 {
			totalTokens = env.Usage.TotalTokens
		}
		if costUSD == 0 {
			costUSD = env.Usage.CostUSD
		}
		if model == "" {
			model = strings.TrimSpace(env.Usage.Model)
		}
		if provider == "" {
			provider = strings.TrimSpace(env.Usage.Provider)
		}
	}
	if tokensIn == 0 && tokensOut == 0 && totalTokens > 0 {
		tokensOut = totalTokens
	}
	if tokensIn <= 0 && tokensOut <= 0 && costUSD <= 0 {
		return
	}
	if provider == "" {
		provider = strings.TrimSpace(step.Engine)
	}
	if provider == "" {
		provider = "workflow"
	}
	nodeID := strings.TrimSpace(step.NodeID)
	if nodeID == "" {
		nodeID = strings.TrimSpace(job.NodeID)
	}
	_ = e.db.RecordUsage(ctx, store.UsageRecord{
		SessionID: job.SessionID,
		NodeID:    nodeID,
		Provider:  provider,
		Model:     model,
		TokensIn:  tokensIn,
		TokensOut: tokensOut,
		CostUSD:   costUSD,
	})
}

func extractStepOutput(raw json.RawMessage) (string, []string) {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed == "{}" || trimmed == "null" {
		return "", nil
	}

	var env stepOutputEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return trimmed, nil
	}

	summary := strings.TrimSpace(env.Summary)
	if summary == "" {
		summary = strings.TrimSpace(env.Message)
	}
	if summary == "" {
		summary = strings.TrimSpace(env.Result)
	}
	if summary == "" {
		summary = strings.TrimSpace(env.Error)
	}
	if summary == "" {
		summary = trimmed
	}

	seen := make(map[string]struct{})
	var artifactIDs []string
	addID := func(id string) {
		id = strings.TrimSpace(id)
		if id == "" {
			return
		}
		if _, ok := seen[id]; ok {
			return
		}
		seen[id] = struct{}{}
		artifactIDs = append(artifactIDs, id)
	}

	for _, id := range env.ArtifactIDs {
		addID(id)
	}
	addID(env.ArtifactID)
	for _, a := range env.Artifacts {
		addID(a.ID)
	}

	return summary, artifactIDs
}

func buildStepPromptWithContext(step store.JobStepRecord, stepsByKey map[string]store.JobStepRecord) string {
	if len(step.DependsOn) == 0 {
		return step.Prompt
	}

	var lines []string
	for _, depKey := range step.DependsOn {
		dep, ok := stepsByKey[depKey]
		if !ok {
			continue
		}
		summary, _ := extractStepOutput(dep.OutputJSON)
		var parts []string
		if summary != "" {
			parts = append(parts, "summary: "+summary)
		}
		if len(dep.ArtifactIDs) > 0 {
			parts = append(parts, "artifacts: ["+strings.Join(dep.ArtifactIDs, ", ")+"]")
		}
		if len(parts) == 0 {
			parts = append(parts, "status: "+dep.Status)
		}
		label := dep.StepKey
		if dep.Name != "" && dep.Name != dep.StepKey {
			label = fmt.Sprintf("%s (%s)", dep.StepKey, dep.Name)
		}
		lines = append(lines, fmt.Sprintf("- %s: %s", label, strings.Join(parts, " | ")))
	}

	if len(lines) == 0 {
		return step.Prompt
	}
	header := "[Upstream Step Results]\n" + strings.Join(lines, "\n")
	if strings.TrimSpace(step.Prompt) == "" {
		return header
	}
	return header + "\n\n" + step.Prompt
}
