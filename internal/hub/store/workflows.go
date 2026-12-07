package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
)

// JobRecord represents a persisted workflow or orchestration job row in jobs.
type JobRecord struct {
	ID              string          `json:"id"`
	Title           string          `json:"title"`
	Kind            string          `json:"kind"`
	Status          string          `json:"status"`
	ExecutionState  string          `json:"execution_state"`
	ValidationState string          `json:"validation_state"`
	AcceptanceState string          `json:"acceptance_state"`
	NodeID          string          `json:"node_id,omitempty"`
	SessionID       string          `json:"session_id,omitempty"`
	PayloadJSON     json.RawMessage `json:"payload,omitempty"`
	Error           string          `json:"error,omitempty"`
	CreatedBy       string          `json:"created_by,omitempty"`
	CreatedAt       time.Time       `json:"created_at"`
	UpdatedAt       time.Time       `json:"updated_at"`
	FinishedAt      *time.Time      `json:"finished_at,omitempty"`
}

// JobStepRecord represents a single step belonging to a job in job_steps.
type JobStepRecord struct {
	ID          string          `json:"id"`
	JobID       string          `json:"job_id"`
	StepIndex   int             `json:"step_index"`
	StepKey     string          `json:"step_key,omitempty"`
	Name        string          `json:"name"`
	Status      string          `json:"status"`
	NodeID      string          `json:"node_id,omitempty"`
	Engine      string          `json:"engine,omitempty"`
	Project     string          `json:"project,omitempty"`
	Prompt      string          `json:"prompt,omitempty"`
	DependsOn   []string        `json:"depends_on,omitempty"`
	CommandID   string          `json:"command_id,omitempty"`
	OutputJSON  json.RawMessage `json:"output,omitempty"`
	ArtifactIDs []string        `json:"artifact_ids,omitempty"`
	Error       string          `json:"error,omitempty"`
	StartedAt   *time.Time      `json:"started_at,omitempty"`
	FinishedAt  *time.Time      `json:"finished_at,omitempty"`
}

// ArtifactRecord represents a stored artifact metadata row in artifacts.
type ArtifactRecord struct {
	ID          string     `json:"id"`
	SessionID   string     `json:"session_id,omitempty"`
	JobID       string     `json:"job_id,omitempty"`
	Name        string     `json:"name"`
	MimeType    string     `json:"mime_type"`
	SizeBytes   int64      `json:"size_bytes"`
	StoragePath string     `json:"storage_path"`
	SHA256      string     `json:"sha256"`
	CreatedAt   time.Time  `json:"created_at"`
	ExpiresAt   *time.Time `json:"expires_at,omitempty"`
}

// CreateJobWithSteps atomically inserts a job and all of its steps in a single transaction.
func (s *Store) CreateJobWithSteps(ctx context.Context, job JobRecord, steps []JobStepRecord) (JobRecord, []JobStepRecord, error) {
	now := time.Now().UTC()
	if job.ID == "" {
		job.ID = uuid.NewString()
	}
	if job.Kind == "" {
		job.Kind = "workflow"
	}
	if job.Status == "" {
		job.Status = "pending"
	}
	if job.ExecutionState == "" {
		job.ExecutionState = "pending"
	}
	if job.ValidationState == "" {
		job.ValidationState = "pending"
	}
	if job.AcceptanceState == "" {
		job.AcceptanceState = "pending"
	}
	if job.CreatedAt.IsZero() {
		job.CreatedAt = now
	} else {
		job.CreatedAt = job.CreatedAt.UTC()
	}
	if job.UpdatedAt.IsZero() {
		job.UpdatedAt = job.CreatedAt
	} else {
		job.UpdatedAt = job.UpdatedAt.UTC()
	}

	allZeroIndices := len(steps) > 1
	for _, st := range steps {
		if st.StepIndex != 0 {
			allZeroIndices = false
			break
		}
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return JobRecord{}, nil, fmt.Errorf("begin create job with steps: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	_, err = tx.ExecContext(ctx,
		`INSERT INTO jobs (
		     id, title, kind, status, execution_state, validation_state, acceptance_state,
		     node_id, session_id, payload_json, error, created_by, created_at, updated_at, finished_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		job.ID, job.Title, job.Kind, job.Status, job.ExecutionState, job.ValidationState, job.AcceptanceState,
		nullString(job.NodeID), nullString(job.SessionID), normalizeJSON(job.PayloadJSON), job.Error,
		nullString(job.CreatedBy), formatTime(job.CreatedAt), formatTime(job.UpdatedAt), formatNullTime(job.FinishedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return JobRecord{}, nil, fmt.Errorf("%w: duplicate job %q", ErrConflict, job.ID)
		}
		return JobRecord{}, nil, fmt.Errorf("insert job: %w", err)
	}

	outSteps := make([]JobStepRecord, len(steps))
	for i, step := range steps {
		if step.ID == "" {
			step.ID = uuid.NewString()
		}
		step.JobID = job.ID
		if allZeroIndices {
			step.StepIndex = i
		}
		if step.Status == "" {
			step.Status = "pending"
		}
		dependsJSON, err := marshalStringSlice(step.DependsOn)
		if err != nil {
			return JobRecord{}, nil, fmt.Errorf("marshal step depends_on: %w", err)
		}
		artifactIDsJSON, err := marshalStringSlice(step.ArtifactIDs)
		if err != nil {
			return JobRecord{}, nil, fmt.Errorf("marshal step artifact_ids: %w", err)
		}

		_, err = tx.ExecContext(ctx,
			`INSERT INTO job_steps (
			     id, job_id, step_index, step_key, name, status, node_id, engine, project, prompt,
			     depends_on_json, command_id, output_json, artifact_ids_json, error, started_at, finished_at
			 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
			step.ID, step.JobID, step.StepIndex, step.StepKey, step.Name, step.Status,
			nullString(step.NodeID), step.Engine, step.Project, step.Prompt,
			dependsJSON, nullString(step.CommandID), normalizeJSON(step.OutputJSON),
			artifactIDsJSON, step.Error, formatNullTime(step.StartedAt), formatNullTime(step.FinishedAt),
		)
		if err != nil {
			if isUniqueConstraintErr(err) {
				return JobRecord{}, nil, fmt.Errorf("%w: duplicate job step index %d", ErrConflict, step.StepIndex)
			}
			return JobRecord{}, nil, fmt.Errorf("insert job step %d: %w", i, err)
		}
		outSteps[i] = step
	}

	if err := tx.Commit(); err != nil {
		return JobRecord{}, nil, fmt.Errorf("commit create job with steps: %w", err)
	}
	return job, outSteps, nil
}

// GetJob retrieves a job and its ordered steps by job ID.
func (s *Store) GetJob(ctx context.Context, id string) (JobRecord, []JobStepRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, title, kind, status, execution_state, validation_state, acceptance_state,
		        node_id, session_id, payload_json, error, created_by, created_at, updated_at, finished_at
		 FROM jobs WHERE id = ?`, id,
	)
	job, err := scanJob(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return JobRecord{}, nil, ErrNotFound
		}
		return JobRecord{}, nil, fmt.Errorf("get job: %w", err)
	}

	steps, err := s.ListJobSteps(ctx, id)
	if err != nil {
		return JobRecord{}, nil, err
	}
	return job, steps, nil
}

// ListJobs returns jobs optionally filtered by status, ordered newest-first.
func (s *Store) ListJobs(ctx context.Context, status string, limit int) ([]JobRecord, error) {
	query := `SELECT id, title, kind, status, execution_state, validation_state, acceptance_state,
	                 node_id, session_id, payload_json, error, created_by, created_at, updated_at, finished_at
	          FROM jobs`
	var args []any
	if status != "" {
		query += " WHERE status = ?"
		args = append(args, status)
	}
	query += " ORDER BY created_at DESC, id DESC"
	if limit > 0 {
		query += " LIMIT ?"
		args = append(args, limit)
	}

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list jobs: %w", err)
	}
	defer rows.Close()

	var out []JobRecord
	for rows.Next() {
		job, err := scanJob(rows)
		if err != nil {
			return nil, fmt.Errorf("scan job: %w", err)
		}
		out = append(out, job)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate jobs: %w", err)
	}
	return out, nil
}

// UpdateJobStates updates lifecycle states, error message, and optional finished_at on a job.
func (s *Store) UpdateJobStates(ctx context.Context, id, status, execState, valState, accState, errMsg string, finishedAt *time.Time) error {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE jobs
		 SET status = CASE WHEN ? != '' THEN ? ELSE status END,
		     execution_state = CASE WHEN ? != '' THEN ? ELSE execution_state END,
		     validation_state = CASE WHEN ? != '' THEN ? ELSE validation_state END,
		     acceptance_state = CASE WHEN ? != '' THEN ? ELSE acceptance_state END,
		     error = ?,
		     finished_at = COALESCE(?, finished_at),
		     updated_at = ?
		 WHERE id = ?`,
		status, status,
		execState, execState,
		valState, valState,
		accState, accState,
		errMsg,
		formatNullTime(finishedAt),
		now,
		id,
	)
	if err != nil {
		return fmt.Errorf("update job states: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update job states rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// ListJobSteps returns all steps for jobID ordered by step_index ascending.
func (s *Store) ListJobSteps(ctx context.Context, jobID string) ([]JobStepRecord, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, job_id, step_index, step_key, name, status, node_id, engine, project, prompt,
		        depends_on_json, command_id, output_json, artifact_ids_json, error, started_at, finished_at
		 FROM job_steps
		 WHERE job_id = ?
		 ORDER BY step_index ASC`,
		jobID,
	)
	if err != nil {
		return nil, fmt.Errorf("list job steps: %w", err)
	}
	defer rows.Close()

	var out []JobStepRecord
	for rows.Next() {
		step, err := scanJobStep(rows)
		if err != nil {
			return nil, fmt.Errorf("scan job step: %w", err)
		}
		out = append(out, step)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate job steps: %w", err)
	}
	return out, nil
}

// UpdateJobStep updates execution state, linked command, output, artifacts, error, and timestamps for a job step.
func (s *Store) UpdateJobStep(ctx context.Context, stepID, status, commandID string, output json.RawMessage, artifactIDs []string, errMsg string, startedAt, finishedAt *time.Time) error {
	hasArtifacts := 0
	artifactsJSON := "[]"
	if artifactIDs != nil {
		hasArtifacts = 1
		var err error
		artifactsJSON, err = marshalStringSlice(artifactIDs)
		if err != nil {
			return fmt.Errorf("marshal step artifact_ids: %w", err)
		}
	}

	res, err := s.writer.ExecContext(ctx,
		`UPDATE job_steps
		 SET status = CASE WHEN ? != '' THEN ? ELSE status END,
		     command_id = COALESCE(?, command_id),
		     output_json = CASE WHEN ? != '' THEN ? ELSE output_json END,
		     artifact_ids_json = CASE WHEN ? = 1 THEN ? ELSE artifact_ids_json END,
		     error = ?,
		     started_at = COALESCE(?, started_at),
		     finished_at = COALESCE(?, finished_at)
		 WHERE id = ?`,
		status, status,
		nullString(commandID),
		string(output), normalizeJSON(output),
		hasArtifacts, artifactsJSON,
		errMsg,
		formatNullTime(startedAt),
		formatNullTime(finishedAt),
		stepID,
	)
	if err != nil {
		return fmt.Errorf("update job step: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update job step rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// GetJobStepByCommandID looks up a job step associated with commandID.
func (s *Store) GetJobStepByCommandID(ctx context.Context, commandID string) (JobStepRecord, error) {
	if strings.TrimSpace(commandID) == "" {
		return JobStepRecord{}, ErrNotFound
	}
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, job_id, step_index, step_key, name, status, node_id, engine, project, prompt,
		        depends_on_json, command_id, output_json, artifact_ids_json, error, started_at, finished_at
		 FROM job_steps
		 WHERE command_id = ?`,
		commandID,
	)
	step, err := scanJobStep(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return JobStepRecord{}, ErrNotFound
		}
		return JobStepRecord{}, fmt.Errorf("get job step by command_id: %w", err)
	}
	return step, nil
}

// CreateArtifact inserts a new artifact metadata record.
func (s *Store) CreateArtifact(ctx context.Context, rec ArtifactRecord) (ArtifactRecord, error) {
	if strings.TrimSpace(rec.Name) == "" {
		return ArtifactRecord{}, errors.New("artifact name must not be empty")
	}
	if strings.TrimSpace(rec.StoragePath) == "" {
		return ArtifactRecord{}, errors.New("artifact storage_path must not be empty")
	}
	if rec.ID == "" {
		rec.ID = uuid.NewString()
	}
	if rec.MimeType == "" {
		rec.MimeType = "application/octet-stream"
	}
	if rec.CreatedAt.IsZero() {
		rec.CreatedAt = time.Now().UTC()
	} else {
		rec.CreatedAt = rec.CreatedAt.UTC()
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO artifacts (
		     id, session_id, job_id, name, mime_type, size_bytes, storage_path, sha256, created_at, expires_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		rec.ID, nullString(rec.SessionID), nullString(rec.JobID), rec.Name, rec.MimeType,
		rec.SizeBytes, rec.StoragePath, rec.SHA256, formatTime(rec.CreatedAt), formatNullTime(rec.ExpiresAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return ArtifactRecord{}, fmt.Errorf("%w: duplicate artifact %q", ErrConflict, rec.ID)
		}
		return ArtifactRecord{}, fmt.Errorf("create artifact: %w", err)
	}
	return rec, nil
}

// GetArtifact fetches an artifact metadata record by ID.
func (s *Store) GetArtifact(ctx context.Context, id string) (ArtifactRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, session_id, job_id, name, mime_type, size_bytes, storage_path, sha256, created_at, expires_at
		 FROM artifacts WHERE id = ?`, id,
	)
	rec, err := scanArtifact(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ArtifactRecord{}, ErrNotFound
		}
		return ArtifactRecord{}, fmt.Errorf("get artifact: %w", err)
	}
	return rec, nil
}

// ListArtifacts lists artifacts optionally filtered by jobID and/or sessionID.
func (s *Store) ListArtifacts(ctx context.Context, jobID, sessionID string) ([]ArtifactRecord, error) {
	var clauses []string
	var args []any

	if jobID != "" {
		clauses = append(clauses, "job_id = ?")
		args = append(args, jobID)
	}
	if sessionID != "" {
		clauses = append(clauses, "session_id = ?")
		args = append(args, sessionID)
	}

	query := `SELECT id, session_id, job_id, name, mime_type, size_bytes, storage_path, sha256, created_at, expires_at
	          FROM artifacts`
	if len(clauses) > 0 {
		query += " WHERE " + strings.Join(clauses, " AND ")
	}
	query += " ORDER BY created_at DESC, id DESC"

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list artifacts: %w", err)
	}
	defer rows.Close()

	var out []ArtifactRecord
	for rows.Next() {
		rec, err := scanArtifact(rows)
		if err != nil {
			return nil, fmt.Errorf("scan artifact: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate artifacts: %w", err)
	}
	return out, nil
}

// DeleteExpiredArtifacts removes expired artifact rows as of now and returns only the SHA256 hashes
// that are no longer referenced by any remaining row in the artifacts table.
func (s *Store) DeleteExpiredArtifacts(ctx context.Context, now time.Time) ([]string, error) {
	nowStr := formatTime(now)

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return nil, fmt.Errorf("begin delete expired artifacts: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	rows, err := tx.QueryContext(ctx,
		`SELECT DISTINCT sha256
		 FROM artifacts
		 WHERE expires_at IS NOT NULL AND expires_at != '' AND expires_at <= ? AND sha256 != ''`,
		nowStr,
	)
	if err != nil {
		return nil, fmt.Errorf("select expired artifact hashes: %w", err)
	}

	var candidates []string
	for rows.Next() {
		var h string
		if err := rows.Scan(&h); err != nil {
			_ = rows.Close()
			return nil, fmt.Errorf("scan expired artifact hash: %w", err)
		}
		candidates = append(candidates, h)
	}
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		return nil, fmt.Errorf("iterate expired artifact hashes: %w", err)
	}
	_ = rows.Close()

	if _, err := tx.ExecContext(ctx,
		`DELETE FROM artifacts
		 WHERE expires_at IS NOT NULL AND expires_at != '' AND expires_at <= ?`,
		nowStr,
	); err != nil {
		return nil, fmt.Errorf("delete expired artifacts: %w", err)
	}

	var unreferenced []string
	for _, h := range candidates {
		var exists int
		err := tx.QueryRowContext(ctx, `SELECT 1 FROM artifacts WHERE sha256 = ? LIMIT 1`, h).Scan(&exists)
		if errors.Is(err, sql.ErrNoRows) {
			unreferenced = append(unreferenced, h)
			continue
		}
		if err != nil {
			return nil, fmt.Errorf("check remaining references for %s: %w", h, err)
		}
	}

	if err := tx.Commit(); err != nil {
		return nil, fmt.Errorf("commit delete expired artifacts: %w", err)
	}
	return unreferenced, nil
}

func scanJob(row interface{ Scan(...any) error }) (JobRecord, error) {
	var (
		j           JobRecord
		nodeID      sql.NullString
		sessionID   sql.NullString
		payloadJSON string
		createdBy   sql.NullString
		createdAt   string
		updatedAt   string
		finishedAt  sql.NullString
	)
	if err := row.Scan(
		&j.ID, &j.Title, &j.Kind, &j.Status, &j.ExecutionState, &j.ValidationState, &j.AcceptanceState,
		&nodeID, &sessionID, &payloadJSON, &j.Error, &createdBy, &createdAt, &updatedAt, &finishedAt,
	); err != nil {
		return JobRecord{}, err
	}
	j.NodeID = nodeID.String
	j.SessionID = sessionID.String
	j.CreatedBy = createdBy.String
	if payloadJSON != "" {
		j.PayloadJSON = json.RawMessage(payloadJSON)
	}
	var err error
	if j.CreatedAt, err = parseTime(createdAt); err != nil {
		return JobRecord{}, err
	}
	if j.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return JobRecord{}, err
	}
	if j.FinishedAt, err = parseNullTime(finishedAt); err != nil {
		return JobRecord{}, err
	}
	return j, nil
}

func scanJobStep(row interface{ Scan(...any) error }) (JobStepRecord, error) {
	var (
		st            JobStepRecord
		nodeID        sql.NullString
		dependsJSON   string
		commandID     sql.NullString
		outputJSON    string
		artifactsJSON string
		startedAt     sql.NullString
		finishedAt    sql.NullString
	)
	if err := row.Scan(
		&st.ID, &st.JobID, &st.StepIndex, &st.StepKey, &st.Name, &st.Status,
		&nodeID, &st.Engine, &st.Project, &st.Prompt,
		&dependsJSON, &commandID, &outputJSON, &artifactsJSON, &st.Error,
		&startedAt, &finishedAt,
	); err != nil {
		return JobStepRecord{}, err
	}
	st.NodeID = nodeID.String
	st.CommandID = commandID.String
	if outputJSON != "" {
		st.OutputJSON = json.RawMessage(outputJSON)
	}
	var err error
	if st.DependsOn, err = unmarshalStringSlice(dependsJSON); err != nil {
		return JobStepRecord{}, fmt.Errorf("unmarshal step depends_on: %w", err)
	}
	if st.ArtifactIDs, err = unmarshalStringSlice(artifactsJSON); err != nil {
		return JobStepRecord{}, fmt.Errorf("unmarshal step artifact_ids: %w", err)
	}
	if st.StartedAt, err = parseNullTime(startedAt); err != nil {
		return JobStepRecord{}, err
	}
	if st.FinishedAt, err = parseNullTime(finishedAt); err != nil {
		return JobStepRecord{}, err
	}
	return st, nil
}

func scanArtifact(row interface{ Scan(...any) error }) (ArtifactRecord, error) {
	var (
		a         ArtifactRecord
		sessionID sql.NullString
		jobID     sql.NullString
		createdAt string
		expiresAt sql.NullString
	)
	if err := row.Scan(
		&a.ID, &sessionID, &jobID, &a.Name, &a.MimeType, &a.SizeBytes,
		&a.StoragePath, &a.SHA256, &createdAt, &expiresAt,
	); err != nil {
		return ArtifactRecord{}, err
	}
	a.SessionID = sessionID.String
	a.JobID = jobID.String
	var err error
	if a.CreatedAt, err = parseTime(createdAt); err != nil {
		return ArtifactRecord{}, err
	}
	if a.ExpiresAt, err = parseNullTime(expiresAt); err != nil {
		return ArtifactRecord{}, err
	}
	return a, nil
}

func marshalStringSlice(items []string) (string, error) {
	if len(items) == 0 {
		return "[]", nil
	}
	b, err := json.Marshal(items)
	if err != nil {
		return "", err
	}
	return string(b), nil
}

func unmarshalStringSlice(raw string) ([]string, error) {
	if raw == "" || raw == "[]" || raw == "null" {
		return nil, nil
	}
	var out []string
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		return nil, err
	}
	return out, nil
}
