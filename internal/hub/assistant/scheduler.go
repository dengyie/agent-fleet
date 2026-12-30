package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const defaultSchedulerInterval = 30 * time.Second

// CronExpr represents a parsed 5-field cron expression: minute hour dom month dow.
type CronExpr struct {
	minutes [60]bool
	hours   [24]bool
	dom     [32]bool
	months  [13]bool
	dow     [7]bool
	domWild bool
	dowWild bool
	raw     string
}

// ParseCron parses a standard 5-field cron expression ("minute hour dom month dow").
// Each field supports "*", "*/n", "n-m", "n-m/s", single integers, and comma-separated lists.
func ParseCron(expr string) (*CronExpr, error) {
	fields := strings.Fields(strings.TrimSpace(expr))
	if len(fields) != 5 {
		return nil, fmt.Errorf("cron expression must have 5 fields, got %d", len(fields))
	}

	c := &CronExpr{
		raw:     strings.TrimSpace(expr),
		domWild: fields[2] == "*",
		dowWild: fields[4] == "*",
	}

	minVals, err := parseCronField(fields[0], 0, 59, false)
	if err != nil {
		return nil, fmt.Errorf("invalid minute field %q: %w", fields[0], err)
	}
	for v := range minVals {
		c.minutes[v] = true
	}

	hourVals, err := parseCronField(fields[1], 0, 23, false)
	if err != nil {
		return nil, fmt.Errorf("invalid hour field %q: %w", fields[1], err)
	}
	for v := range hourVals {
		c.hours[v] = true
	}

	domVals, err := parseCronField(fields[2], 1, 31, false)
	if err != nil {
		return nil, fmt.Errorf("invalid day-of-month field %q: %w", fields[2], err)
	}
	for v := range domVals {
		c.dom[v] = true
	}

	monthVals, err := parseCronField(fields[3], 1, 12, false)
	if err != nil {
		return nil, fmt.Errorf("invalid month field %q: %w", fields[3], err)
	}
	for v := range monthVals {
		c.months[v] = true
	}

	dowVals, err := parseCronField(fields[4], 0, 6, true)
	if err != nil {
		return nil, fmt.Errorf("invalid day-of-week field %q: %w", fields[4], err)
	}
	for v := range dowVals {
		c.dow[v] = true
	}

	return c, nil
}

func parseCronField(field string, minVal, maxVal int, isDOW bool) (map[int]bool, error) {
	if field == "" {
		return nil, errors.New("empty field")
	}
	out := make(map[int]bool)
	parts := strings.Split(field, ",")
	for _, part := range parts {
		part = strings.TrimSpace(part)
		if part == "" {
			return nil, errors.New("empty list element")
		}
		if err := expandCronPart(part, minVal, maxVal, isDOW, out); err != nil {
			return nil, err
		}
	}
	if len(out) == 0 {
		return nil, errors.New("field matched no values")
	}
	return out, nil
}

func expandCronPart(part string, minVal, maxVal int, isDOW bool, out map[int]bool) error {
	step := 1
	base := part
	if strings.Contains(part, "/") {
		halves := strings.Split(part, "/")
		if len(halves) != 2 {
			return fmt.Errorf("invalid step syntax %q", part)
		}
		base = halves[0]
		s, err := strconv.Atoi(halves[1])
		if err != nil || s <= 0 {
			return fmt.Errorf("invalid step value %q", halves[1])
		}
		step = s
	}

	effectiveMax := maxVal
	if isDOW {
		effectiveMax = 7
	}

	var start, end int
	switch {
	case base == "*":
		start, end = minVal, maxVal
	case strings.Contains(base, "-"):
		bounds := strings.Split(base, "-")
		if len(bounds) != 2 {
			return fmt.Errorf("invalid range %q", base)
		}
		var err error
		start, err = strconv.Atoi(bounds[0])
		if err != nil {
			return fmt.Errorf("invalid range start %q", bounds[0])
		}
		end, err = strconv.Atoi(bounds[1])
		if err != nil {
			return fmt.Errorf("invalid range end %q", bounds[1])
		}
		if start < minVal || end > effectiveMax || start > end {
			return fmt.Errorf("range %d-%d out of bounds [%d,%d]", start, end, minVal, effectiveMax)
		}
	default:
		val, err := strconv.Atoi(base)
		if err != nil {
			return fmt.Errorf("invalid number %q", base)
		}
		if val < minVal || val > effectiveMax {
			return fmt.Errorf("value %d out of bounds [%d,%d]", val, minVal, effectiveMax)
		}
		if strings.Contains(part, "/") {
			start, end = val, maxVal
		} else {
			start, end = val, val
		}
	}

	for v := start; v <= end; v += step {
		if isDOW && v == 7 {
			out[0] = true
		} else {
			out[v] = true
		}
	}
	return nil
}

// NextRun returns the earliest UTC timestamp strictly after `after` matching the cron schedule.
func (c *CronExpr) NextRun(after time.Time) (time.Time, error) {
	if c == nil {
		return time.Time{}, errors.New("cron expression is nil")
	}

	t := after.UTC().Truncate(time.Minute).Add(time.Minute)
	limitYear := t.Year() + 5

	for t.Year() <= limitYear {
		if !c.months[int(t.Month())] {
			t = time.Date(t.Year(), t.Month()+1, 1, 0, 0, 0, 0, time.UTC)
			continue
		}
		if !c.matchesDay(t) {
			t = time.Date(t.Year(), t.Month(), t.Day()+1, 0, 0, 0, 0, time.UTC)
			continue
		}
		if !c.hours[t.Hour()] {
			t = time.Date(t.Year(), t.Month(), t.Day(), t.Hour()+1, 0, 0, 0, time.UTC)
			continue
		}
		if !c.minutes[t.Minute()] {
			t = t.Add(time.Minute)
			continue
		}
		return t, nil
	}
	return time.Time{}, fmt.Errorf("no matching run time found within 5 years for %q", c.raw)
}

func (c *CronExpr) matchesDay(t time.Time) bool {
	domMatch := c.dom[t.Day()]
	dowMatch := c.dow[int(t.Weekday())]
	switch {
	case c.domWild && c.dowWild:
		return true
	case c.domWild:
		return dowMatch
	case c.dowWild:
		return domMatch
	default:
		return domMatch || dowMatch
	}
}

// NodeCommandDispatcher executes a scheduled command targeting a fleet node.
type NodeCommandDispatcher interface {
	DispatchNodeCommand(ctx context.Context, nodeID string, payload json.RawMessage) error
}

// SchedulerConfig configures the recurring cron Scheduler.
type SchedulerConfig struct {
	Store       *store.Store
	Assistant   *Service
	Workflows   WorkflowCreator
	NodeCommand NodeCommandDispatcher
	Interval    time.Duration
}

// Scheduler polls due cron schedules and executes them with an in-memory overlap guard.
type Scheduler struct {
	store     *store.Store
	assistant *Service
	workflows WorkflowCreator
	nodeCmd   NodeCommandDispatcher
	interval  time.Duration

	mu     sync.Mutex
	active map[string]bool
}

// NewScheduler constructs a Scheduler from cfg.
func NewScheduler(cfg SchedulerConfig) *Scheduler {
	interval := cfg.Interval
	if interval <= 0 {
		interval = defaultSchedulerInterval
	}
	return &Scheduler{
		store:     cfg.Store,
		assistant: cfg.Assistant,
		workflows: cfg.Workflows,
		nodeCmd:   cfg.NodeCommand,
		interval:  interval,
		active:    make(map[string]bool),
	}
}

// Run ticks every configured interval until ctx is cancelled, waiting for in-flight ticks to finish.
func (s *Scheduler) Run(ctx context.Context) error {
	ticker := time.NewTicker(s.interval)
	defer ticker.Stop()

	var wg sync.WaitGroup
	defer wg.Wait()

	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case now := <-ticker.C:
			wg.Add(1)
			go func(ts time.Time) {
				defer wg.Done()
				_ = s.Tick(ctx, ts.UTC())
			}(now)
		}
	}
}

// IsActive reports whether scheduleID currently has an in-flight execution.
func (s *Scheduler) IsActive(scheduleID string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.active[scheduleID]
}

// Tick queries due schedules as of now, skips any already running under the overlap guard,
// executes each due action, and updates last_run_at and next_run_at in store.
func (s *Scheduler) Tick(ctx context.Context, now time.Time) error {
	if s == nil || s.store == nil {
		return errors.New("scheduler store is not configured")
	}
	nowUTC := now.UTC()

	// Hold s.mu across ListDueSchedules and active reservation so a concurrent Tick
	// cannot read a stale due row before MarkScheduleRun commits and clears active.
	s.mu.Lock()
	due, err := s.store.ListDueSchedules(ctx, nowUTC)
	if err != nil {
		s.mu.Unlock()
		return fmt.Errorf("list due schedules: %w", err)
	}
	toRun := make([]store.ScheduleRecord, 0, len(due))
	for _, sch := range due {
		if s.active[sch.ID] {
			continue
		}
		s.active[sch.ID] = true
		toRun = append(toRun, sch)
	}
	s.mu.Unlock()

	if len(toRun) == 0 {
		return nil
	}

	var (
		wg   sync.WaitGroup
		errM sync.Mutex
		errs []error
	)

	for _, sch := range toRun {
		wg.Add(1)
		go func(rec store.ScheduleRecord) {
			defer func() {
				s.mu.Lock()
				delete(s.active, rec.ID)
				s.mu.Unlock()
				wg.Done()
			}()

			if execErr := s.runSchedule(ctx, rec, nowUTC); execErr != nil {
				errM.Lock()
				errs = append(errs, execErr)
				errM.Unlock()
			}
		}(sch)
	}

	wg.Wait()
	return errors.Join(errs...)
}

func (s *Scheduler) runSchedule(ctx context.Context, sch store.ScheduleRecord, now time.Time) error {
	cronExpr, parseErr := ParseCron(sch.CronExpr)
	var (
		nextRun time.Time
		nextErr error
	)
	if parseErr == nil {
		nextRun, nextErr = cronExpr.NextRun(now)
	}
	execErr := s.executeAction(ctx, sch)

	if parseErr != nil {
		return errors.Join(execErr, fmt.Errorf("schedule %s cron %q: %w", sch.ID, sch.CronExpr, parseErr))
	}
	if nextErr != nil {
		return errors.Join(execErr, fmt.Errorf("schedule %s next run: %w", sch.ID, nextErr))
	}

	markCtx, cancelMark := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer cancelMark()
	if markErr := s.store.MarkScheduleRun(markCtx, sch.ID, now, &nextRun); markErr != nil {
		return errors.Join(execErr, fmt.Errorf("schedule %s mark run: %w", sch.ID, markErr))
	}
	return execErr
}

func (s *Scheduler) executeAction(ctx context.Context, sch store.ScheduleRecord) error {
	switch strings.ToLower(strings.TrimSpace(sch.Action)) {
	case "assistant_prompt":
		if s.assistant == nil {
			return errors.New("assistant service is not configured for assistant_prompt schedule")
		}
		var payload struct {
			SessionID string `json:"session_id"`
			Prompt    string `json:"prompt"`
			ModelID   string `json:"model_id"`
		}
		if len(sch.Payload) > 0 {
			if err := json.Unmarshal(sch.Payload, &payload); err != nil {
				return fmt.Errorf("invalid assistant_prompt payload: %w", err)
			}
		}
		prompt := strings.TrimSpace(payload.Prompt)
		if prompt == "" {
			return errors.New("assistant_prompt schedule requires payload.prompt")
		}
		sessionID := strings.TrimSpace(payload.SessionID)
		if sessionID == "" {
			sessionID = "schedule-" + sch.ID
		}
		_, err := s.assistant.Chat(ctx, ChatRequest{
			SessionID: sessionID,
			Prompt:    prompt,
			ModelID:   strings.TrimSpace(payload.ModelID),
		}, nil)
		return err

	case "workflow":
		if s.workflows == nil {
			return errors.New("workflow creator is not configured for workflow schedule")
		}
		var payload struct {
			Title   string `json:"title"`
			NodeID  string `json:"node_id"`
			Engine  string `json:"engine"`
			Project string `json:"project"`
			Prompt  string `json:"prompt"`
		}
		if len(sch.Payload) > 0 {
			if err := json.Unmarshal(sch.Payload, &payload); err != nil {
				return fmt.Errorf("invalid workflow payload: %w", err)
			}
		}
		title := strings.TrimSpace(payload.Title)
		if title == "" {
			title = sch.Name
		}
		nodeID := strings.TrimSpace(payload.NodeID)
		if nodeID == "" {
			nodeID = sch.NodeID
		}
		prompt := strings.TrimSpace(payload.Prompt)
		if prompt == "" {
			return errors.New("workflow schedule requires payload.prompt")
		}
		_, err := s.workflows.CreateQuickJob(
			ctx,
			title,
			nodeID,
			strings.TrimSpace(payload.Engine),
			strings.TrimSpace(payload.Project),
			prompt,
		)
		return err

	case "node_command":
		if s.nodeCmd == nil {
			return errors.New("node command dispatcher is not configured for node_command schedule")
		}
		nodeID := strings.TrimSpace(sch.NodeID)
		if nodeID == "" && len(sch.Payload) > 0 {
			var probe struct {
				NodeID string `json:"node_id"`
			}
			if err := json.Unmarshal(sch.Payload, &probe); err == nil {
				nodeID = strings.TrimSpace(probe.NodeID)
			}
		}
		if nodeID == "" {
			return errors.New("node_command schedule requires node_id")
		}
		return s.nodeCmd.DispatchNodeCommand(ctx, nodeID, sch.Payload)

	default:
		return fmt.Errorf("unsupported schedule action %q", sch.Action)
	}
}
