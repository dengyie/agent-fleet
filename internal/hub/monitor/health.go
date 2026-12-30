package monitor

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const (
	// SettingsKeyKomari is the store settings key for encrypted Komari integration settings.
	SettingsKeyKomari = "monitor.komari"

	// DefaultInterval is the default monitoring check cadence.
	DefaultInterval = 30 * time.Second

	// DefaultFailureThreshold is the number of consecutive failing checks required to open an incident.
	DefaultFailureThreshold = 3

	// DefaultRecoveryThreshold is the number of consecutive healthy checks required to auto-resolve an incident.
	DefaultRecoveryThreshold = 2

	StatusHealthy   = "healthy"
	StatusDegraded  = "degraded"
	StatusUnhealthy = "unhealthy"
	StatusUnknown   = "unknown"
)

// KomariConfig configures the read-only Komari external monitor connector.
type KomariConfig struct {
	Enabled  bool   `json:"enabled"`
	BaseURL  string `json:"base_url"`
	APIToken string `json:"api_token"`
}

// KomariNode represents a node status entry returned by Komari's /api/public or /api/nodes API.
type KomariNode struct {
	UUID          string  `json:"uuid,omitempty"`
	Name          string  `json:"name"`
	Region        string  `json:"region,omitempty"`
	OS            string  `json:"os,omitempty"`
	Online        bool    `json:"online"`
	CPUUsage      float64 `json:"cpu_usage,omitempty"`
	MemUsedBytes  uint64  `json:"mem_used_bytes,omitempty"`
	MemTotalBytes uint64  `json:"mem_total_bytes,omitempty"`
	UpdatedAt     string  `json:"updated_at,omitempty"`
}

// KomariSummary summarizes node availability reported by Komari.
type KomariSummary struct {
	Enabled     bool         `json:"enabled"`
	TotalNodes  int          `json:"total_nodes"`
	OnlineNodes int          `json:"online_nodes"`
	Nodes       []KomariNode `json:"nodes"`
	FetchedAt   time.Time    `json:"fetched_at"`
}

// Dimensions captures the 4-dimension service health evaluation plus the aggregated overall status.
type Dimensions struct {
	HostReachability     string `json:"host_reachability"`     // "healthy" | "degraded" | "unhealthy" | "unknown"
	ProcessState         string `json:"process_state"`         // "healthy" | "unhealthy" | "unknown"
	ApplicationHealth    string `json:"application_health"`    // "healthy" | "unhealthy" | "unknown"
	ExternalAvailability string `json:"external_availability"` // "healthy" | "unhealthy" | "unknown"
	OverallStatus        string `json:"overall_status"`        // "healthy" | "degraded" | "unhealthy" | "unknown"
}

// ServiceMeta holds probe metadata and configuration embedded in ServiceRecord.MetaJSON.
type ServiceMeta struct {
	Dimensions   Dimensions `json:"dimensions"`
	HTTPCode     int        `json:"http_code,omitempty"`
	LatencyMs    int64      `json:"latency_ms,omitempty"`
	LastError    string     `json:"last_error,omitempty"`
	ExternalURL  string     `json:"external_url,omitempty"`
	ProcessName  string     `json:"process_name,omitempty"`
	ProcessState string     `json:"process_state,omitempty"`
	KomariNode   string     `json:"komari_node,omitempty"`
	CheckedAt    *time.Time `json:"checked_at,omitempty"`
}

// ServiceInspector optionally inspects live process state on a node (e.g. via service.inspect RPC).
type ServiceInspector interface {
	InspectService(ctx context.Context, nodeID string, svc store.ServiceRecord) (string, error)
}

// ManagerConfig configures a service health Manager.
type ManagerConfig struct {
	Store        *store.Store
	KeyRing      *hubcrypto.KeyRing
	Broker       *realtime.Broker
	Notifier     *Notifier
	Inspector    ServiceInspector
	HTTPClient   *http.Client
	Interval     time.Duration
	ProbeTimeout time.Duration
	AllowPrivate bool
	Now          func() time.Time
}

type serviceStreak struct {
	mu                   sync.Mutex
	consecutiveFailures  int
	consecutiveSuccesses int
	hadUnhealthy         bool
}

// Manager executes 4-dimension health checks, TTL staleness degradation, and incident state transitions.
type Manager struct {
	store        *store.Store
	keyRing      *hubcrypto.KeyRing
	broker       *realtime.Broker
	notifier     *Notifier
	inspector    ServiceInspector
	configMu     sync.RWMutex
	httpClient   *http.Client
	interval     time.Duration
	probeTimeout time.Duration
	allowPrivate bool
	nowFn        func() time.Time

	statesMu sync.Mutex
	states   map[string]*serviceStreak
}

// NewManager creates a monitoring Manager from cfg.
func NewManager(cfg ManagerConfig) *Manager {
	interval := cfg.Interval
	if interval <= 0 {
		interval = DefaultInterval
	}
	probeTimeout := cfg.ProbeTimeout
	if probeTimeout <= 0 {
		probeTimeout = defaultProbeTimeout
	}
	client := cfg.HTTPClient
	if client == nil {
		client = SafeHTTPClient(probeTimeout, cfg.AllowPrivate)
	}
	nowFn := cfg.Now
	if nowFn == nil {
		nowFn = func() time.Time { return time.Now().UTC() }
	}
	return &Manager{
		store:        cfg.Store,
		keyRing:      cfg.KeyRing,
		broker:       cfg.Broker,
		notifier:     cfg.Notifier,
		inspector:    cfg.Inspector,
		httpClient:   client,
		interval:     interval,
		probeTimeout: probeTimeout,
		allowPrivate: cfg.AllowPrivate,
		nowFn:        nowFn,
		states:       make(map[string]*serviceStreak),
	}
}

// AllowPrivate reports whether this Manager permits private/loopback probe destinations.
func (m *Manager) AllowPrivate() bool {
	if m == nil {
		return false
	}
	m.configMu.RLock()
	defer m.configMu.RUnlock()
	return m.allowPrivate
}

// SetAllowPrivateForTest toggles private/loopback probe targets in tests in a
// race-safe way, updating the Manager's HTTP client and attached Notifier.
func (m *Manager) SetAllowPrivateForTest(allow bool) {
	if m == nil {
		return
	}
	m.configMu.Lock()
	m.allowPrivate = allow
	m.httpClient = SafeHTTPClient(m.probeTimeout, allow)
	notifier := m.notifier
	m.configMu.Unlock()
	if notifier != nil {
		notifier.SetAllowPrivateForTest(allow)
	}
}

func (m *Manager) probeConfigSnapshot() (*http.Client, bool) {
	m.configMu.RLock()
	defer m.configMu.RUnlock()
	return m.httpClient, m.allowPrivate
}

// OnServiceDeleted removes cached health-check streak state for a deleted service.
func (m *Manager) OnServiceDeleted(serviceID string) {
	if m == nil || serviceID == "" {
		return
	}
	m.statesMu.Lock()
	delete(m.states, serviceID)
	m.statesMu.Unlock()
}

// SaveKomariConfig encrypts and persists KomariConfig under "monitor.komari".
func SaveKomariConfig(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing, cfg KomariConfig) error {
	cfg.BaseURL = strings.TrimRight(strings.TrimSpace(cfg.BaseURL), "/")
	cfg.APIToken = strings.TrimSpace(cfg.APIToken)
	return saveEncryptedSetting(ctx, st, keyRing, SettingsKeyKomari, cfg)
}

// LoadKomariConfig loads and decrypts KomariConfig from the settings store.
func LoadKomariConfig(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing) (KomariConfig, error) {
	var cfg KomariConfig
	_, err := loadEncryptedSetting(ctx, st, keyRing, SettingsKeyKomari, &cfg)
	if err != nil {
		return KomariConfig{}, err
	}
	return cfg, nil
}

// MaskedKomariConfig returns a copy of cfg with APIToken masked.
func MaskedKomariConfig(cfg KomariConfig) KomariConfig {
	cfg.APIToken = maskSecret(cfg.APIToken)
	return cfg
}

// FetchKomariSummary loads the encrypted KomariConfig and queries the Komari summary API.
func (m *Manager) FetchKomariSummary(ctx context.Context) (KomariSummary, error) {
	if m == nil || m.store == nil {
		return KomariSummary{}, errors.New("monitor store must not be nil")
	}
	cfg, err := LoadKomariConfig(ctx, m.store, m.keyRing)
	if err != nil {
		return KomariSummary{}, fmt.Errorf("load komari config: %w", err)
	}
	client, allowPrivate := m.probeConfigSnapshot()
	return FetchKomariSummary(ctx, cfg, client, allowPrivate)
}

// FetchKomariSummary queries a Komari instance's read-only /api/nodes or /api/public endpoint.
func FetchKomariSummary(ctx context.Context, cfg KomariConfig, client *http.Client, allowPrivate bool) (KomariSummary, error) {
	if !cfg.Enabled {
		return KomariSummary{Enabled: false}, nil
	}
	baseURL := strings.TrimRight(strings.TrimSpace(cfg.BaseURL), "/")
	if baseURL == "" {
		return KomariSummary{}, errors.New("komari base_url must not be empty when enabled")
	}
	if _, err := ValidateProbeURL(baseURL, allowPrivate); err != nil {
		return KomariSummary{}, fmt.Errorf("validate komari base_url: %w", err)
	}
	if client == nil {
		client = SafeHTTPClient(defaultProbeTimeout, allowPrivate)
	}

	paths := []string{"/api/public", "/api/nodes"}
	if strings.TrimSpace(cfg.APIToken) != "" {
		paths = []string{"/api/nodes", "/api/public"}
	}

	var lastErr error
	for _, p := range paths {
		summary, err := queryKomariEndpoint(ctx, client, baseURL+p, cfg.APIToken, allowPrivate)
		if err == nil {
			summary.Enabled = true
			return summary, nil
		}
		lastErr = err
	}
	return KomariSummary{}, lastErr
}

func queryKomariEndpoint(ctx context.Context, client *http.Client, endpoint, token string, allowPrivate bool) (KomariSummary, error) {
	if _, err := ValidateProbeURL(endpoint, allowPrivate); err != nil {
		return KomariSummary{}, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return KomariSummary{}, fmt.Errorf("build komari request: %w", err)
	}
	req.Header.Set("Accept", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}

	resp, err := client.Do(req)
	if err != nil {
		return KomariSummary{}, fmt.Errorf("komari request %s: %w", endpoint, err)
	}
	defer resp.Body.Close()

	body, err := io.ReadAll(io.LimitReader(resp.Body, 2<<20))
	if err != nil {
		return KomariSummary{}, fmt.Errorf("read komari response: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return KomariSummary{}, fmt.Errorf("komari %s returned status %d", endpoint, resp.StatusCode)
	}

	nodes, err := parseKomariNodes(body)
	if err != nil {
		return KomariSummary{}, err
	}

	online := 0
	for _, n := range nodes {
		if n.Online {
			online++
		}
	}
	return KomariSummary{
		Enabled:     true,
		TotalNodes:  len(nodes),
		OnlineNodes: online,
		Nodes:       nodes,
		FetchedAt:   time.Now().UTC(),
	}, nil
}

type komariRawNode struct {
	UUID          string  `json:"uuid"`
	ID            string  `json:"id"`
	Name          string  `json:"name"`
	Region        string  `json:"region"`
	OS            string  `json:"os"`
	Online        *bool   `json:"online"`
	Status        string  `json:"status"`
	CPU           float64 `json:"cpu"`
	CPUUsage      float64 `json:"cpu_usage"`
	MemUsed       uint64  `json:"mem_used"`
	MemUsedBytes  uint64  `json:"mem_used_bytes"`
	MemTotal      uint64  `json:"mem_total"`
	MemTotalBytes uint64  `json:"mem_total_bytes"`
	UpdatedAt     string  `json:"updated_at"`
}

func parseKomariNodes(body []byte) ([]KomariNode, error) {
	var rawList []komariRawNode
	if err := json.Unmarshal(body, &rawList); err != nil {
		var envelope struct {
			Data  []komariRawNode `json:"data"`
			Nodes []komariRawNode `json:"nodes"`
		}
		if envErr := json.Unmarshal(body, &envelope); envErr != nil {
			return nil, fmt.Errorf("decode komari response: %w", envErr)
		}
		if envelope.Data != nil {
			rawList = envelope.Data
		} else {
			rawList = envelope.Nodes
		}
	}

	out := make([]KomariNode, 0, len(rawList))
	for _, r := range rawList {
		id := r.UUID
		if id == "" {
			id = r.ID
		}
		online := false
		if r.Online != nil {
			online = *r.Online
		} else {
			st := strings.ToLower(strings.TrimSpace(r.Status))
			online = st == "online" || st == "up" || st == "healthy"
		}
		cpu := r.CPUUsage
		if cpu == 0 {
			cpu = r.CPU
		}
		memUsed := r.MemUsedBytes
		if memUsed == 0 {
			memUsed = r.MemUsed
		}
		memTotal := r.MemTotalBytes
		if memTotal == 0 {
			memTotal = r.MemTotal
		}
		out = append(out, KomariNode{
			UUID:          id,
			Name:          r.Name,
			Region:        r.Region,
			OS:            r.OS,
			Online:        online,
			CPUUsage:      cpu,
			MemUsedBytes:  memUsed,
			MemTotalBytes: memTotal,
			UpdatedAt:     r.UpdatedAt,
		})
	}
	return out, nil
}

// Run executes periodic health checks and stale evaluations until ctx is cancelled.
func (m *Manager) Run(ctx context.Context) error {
	if m == nil || m.store == nil {
		return errors.New("monitor store must not be nil")
	}
	ticker := time.NewTicker(m.interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-ticker.C:
			_ = m.RunOnce(ctx)
		}
	}
}

// RunOnce runs a single monitoring sweep across all registered services and evaluates stale TTLs.
func (m *Manager) RunOnce(ctx context.Context) error {
	if m == nil || m.store == nil {
		return errors.New("monitor store must not be nil")
	}
	services, err := m.store.ListServices(ctx, "")
	if err != nil {
		return fmt.Errorf("list services: %w", err)
	}

	var komariSummary *KomariSummary
	if s, kErr := m.FetchKomariSummary(ctx); kErr == nil && s.Enabled {
		komariSummary = &s
	}

	const maxConcurrentProbes = 8
	sem := make(chan struct{}, maxConcurrentProbes)
	var (
		wg    sync.WaitGroup
		errMu sync.Mutex
		errs  []error
	)
	for _, svc := range services {
		if ctx.Err() != nil {
			errMu.Lock()
			errs = append(errs, ctx.Err())
			errMu.Unlock()
			break
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(serviceID string) {
			defer wg.Done()
			defer func() { <-sem }()
			if _, checkErr := m.checkServiceWithKomari(ctx, serviceID, komariSummary); checkErr != nil {
				errMu.Lock()
				errs = append(errs, checkErr)
				errMu.Unlock()
			}
		}(svc.ID)
	}
	wg.Wait()
	if _, staleErr := m.EvaluateStale(ctx, m.nowFn()); staleErr != nil {
		errs = append(errs, staleErr)
	}
	return errors.Join(errs...)
}

// CheckService evaluates all 4 health dimensions for serviceID, persists the result,
// and drives the incident state machine (open at 3 fails, resolve at 2 passes).
func (m *Manager) CheckService(ctx context.Context, serviceID string) (store.ServiceRecord, error) {
	var komariSummary *KomariSummary
	if s, err := m.FetchKomariSummary(ctx); err == nil && s.Enabled {
		komariSummary = &s
	}
	return m.checkServiceWithKomari(ctx, serviceID, komariSummary)
}

func (m *Manager) checkServiceWithKomari(ctx context.Context, serviceID string, komariSummary *KomariSummary) (store.ServiceRecord, error) {
	if m == nil || m.store == nil {
		return store.ServiceRecord{}, errors.New("monitor store must not be nil")
	}

	streak := m.getOrCreateStreak(serviceID)
	streak.mu.Lock()
	defer streak.mu.Unlock()

	svc, err := m.store.GetService(ctx, serviceID)
	if err != nil {
		return store.ServiceRecord{}, err
	}

	now := m.nowFn().UTC()
	meta := parseServiceMeta(svc.MetaJSON)

	var (
		node      store.NodeRecord
		hasNode   bool
		nodeFound bool
	)
	if svc.NodeID != "" {
		n, nErr := m.store.GetNode(ctx, svc.NodeID)
		if nErr == nil {
			node = n
			hasNode = true
			nodeFound = true
		}
	}

	hostStatus := evaluateHostDimension(node, nodeFound, now, 2*m.interval)
	procStatus := m.evaluateProcessDimension(ctx, svc, node, hasNode, &meta)
	appStatus, httpCode, latencyMs, probeErr := m.evaluateApplicationDimension(ctx, svc)
	extStatus := m.evaluateExternalDimension(ctx, svc, node, hasNode, meta, komariSummary)

	dims := Dimensions{
		HostReachability:     hostStatus,
		ProcessState:         procStatus,
		ApplicationHealth:    appStatus,
		ExternalAvailability: extStatus,
	}
	dims.OverallStatus = aggregateDimensions(dims)

	meta.Dimensions = dims
	meta.HTTPCode = httpCode
	meta.LatencyMs = latencyMs
	meta.LastError = probeErr
	meta.CheckedAt = &now

	metaBytes, err := json.Marshal(meta)
	if err != nil {
		return store.ServiceRecord{}, fmt.Errorf("marshal service meta: %w", err)
	}

	if err := m.store.UpdateServiceHealth(ctx, svc.ID, dims.OverallStatus, metaBytes, now); err != nil {
		return store.ServiceRecord{}, err
	}

	svc.Status = dims.OverallStatus
	svc.MetaJSON = metaBytes
	svc.LastCheckedAt = &now
	svc.UpdatedAt = now

	if m.broker != nil {
		m.broker.Publish("service.updated", svc)
	}

	if err := m.advanceIncidentStateLocked(ctx, streak, svc, dims, probeErr, now); err != nil {
		return svc, err
	}
	return svc, nil
}

// EvaluateStale transitions services whose LastCheckedAt is older than 2*interval to StatusUnknown.
func (m *Manager) EvaluateStale(ctx context.Context, now time.Time) (int, error) {
	if m == nil || m.store == nil {
		return 0, errors.New("monitor store must not be nil")
	}
	if now.IsZero() {
		now = m.nowFn()
	}
	now = now.UTC()
	ttl := 2 * m.interval

	services, err := m.store.ListServices(ctx, "")
	if err != nil {
		return 0, fmt.Errorf("list services for stale check: %w", err)
	}

	transitioned := 0
	for _, svc := range services {
		if svc.LastCheckedAt == nil || svc.Status == StatusUnknown {
			continue
		}
		if now.Sub(*svc.LastCheckedAt) <= ttl {
			continue
		}

		streak := m.getOrCreateStreak(svc.ID)
		streak.mu.Lock()
		// Re-read inside streak lock to avoid clobbering a concurrent CheckService.
		fresh, getErr := m.store.GetService(ctx, svc.ID)
		if getErr != nil || fresh.LastCheckedAt == nil || fresh.Status == StatusUnknown || now.Sub(*fresh.LastCheckedAt) <= ttl {
			streak.mu.Unlock()
			continue
		}

		meta := parseServiceMeta(fresh.MetaJSON)
		if meta.Dimensions.HostReachability == StatusHealthy {
			meta.Dimensions.HostReachability = StatusUnknown
		}
		meta.Dimensions.OverallStatus = StatusUnknown
		metaBytes, marshalErr := json.Marshal(meta)
		if marshalErr != nil {
			streak.mu.Unlock()
			return transitioned, fmt.Errorf("marshal stale service meta: %w", marshalErr)
		}

		if updErr := m.store.UpdateServiceHealth(ctx, fresh.ID, StatusUnknown, metaBytes, *fresh.LastCheckedAt); updErr != nil {
			streak.mu.Unlock()
			return transitioned, updErr
		}
		streak.consecutiveFailures = 0
		streak.consecutiveSuccesses = 0
		streak.hadUnhealthy = false
		streak.mu.Unlock()

		fresh.Status = StatusUnknown
		fresh.MetaJSON = metaBytes
		if m.broker != nil {
			m.broker.Publish("service.updated", fresh)
		}
		transitioned++
	}
	return transitioned, nil
}

// NotifyNodeOffline dispatches a node.offline alert when configured.
func (m *Manager) NotifyNodeOffline(ctx context.Context, node store.NodeRecord) error {
	if m == nil || m.notifier == nil {
		return nil
	}
	return m.notifier.Notify(ctx, AlertEvent{
		Kind:       "node.offline",
		Severity:   "warning",
		Title:      fmt.Sprintf("Node %s offline", node.Name),
		Summary:    fmt.Sprintf("Node %s (%s) is no longer reachable.", node.Name, node.ID),
		NodeID:     node.ID,
		Status:     node.Status,
		OccurredAt: m.nowFn().UTC(),
	})
}

func (m *Manager) getOrCreateStreak(serviceID string) *serviceStreak {
	m.statesMu.Lock()
	defer m.statesMu.Unlock()
	st, ok := m.states[serviceID]
	if !ok {
		st = &serviceStreak{}
		m.states[serviceID] = st
	}
	return st
}

func (m *Manager) advanceIncidentStateLocked(
	ctx context.Context,
	streak *serviceStreak,
	svc store.ServiceRecord,
	dims Dimensions,
	probeErr string,
	now time.Time,
) error {
	switch dims.OverallStatus {
	case StatusUnhealthy, StatusDegraded:
		streak.consecutiveFailures++
		streak.consecutiveSuccesses = 0
		if dims.OverallStatus == StatusUnhealthy {
			streak.hadUnhealthy = true
		}
		if streak.consecutiveFailures < DefaultFailureThreshold {
			return nil
		}

		_, findErr := m.store.FindOpenIncidentByService(ctx, svc.ID)
		if findErr == nil {
			return nil
		}
		if !errors.Is(findErr, store.ErrNotFound) {
			return findErr
		}

		severity := "warning"
		if streak.hadUnhealthy || dims.OverallStatus == StatusUnhealthy {
			severity = "critical"
		}
		summary := buildIncidentSummary(dims, probeErr)
		inc, createErr := m.store.CreateIncident(ctx, store.IncidentRecord{
			ServiceID: svc.ID,
			NodeID:    svc.NodeID,
			Severity:  severity,
			Title:     fmt.Sprintf("%s is %s", svc.Name, dims.OverallStatus),
			Summary:   summary,
			Status:    "open",
			OpenedAt:  now,
		})
		if createErr != nil {
			return createErr
		}
		if m.broker != nil {
			m.broker.Publish("incident.updated", inc)
		}
		if m.notifier != nil {
			_ = m.notifier.Notify(ctx, AlertEvent{
				Kind:       "incident.opened",
				Severity:   inc.Severity,
				Title:      inc.Title,
				Summary:    inc.Summary,
				ServiceID:  svc.ID,
				NodeID:     svc.NodeID,
				IncidentID: inc.ID,
				Status:     inc.Status,
				OccurredAt: now,
			})
		}

	case StatusHealthy:
		streak.consecutiveSuccesses++
		streak.consecutiveFailures = 0
		streak.hadUnhealthy = false
		if streak.consecutiveSuccesses < DefaultRecoveryThreshold {
			return nil
		}

		openInc, findErr := m.store.FindOpenIncidentByService(ctx, svc.ID)
		if errors.Is(findErr, store.ErrNotFound) {
			return nil
		}
		if findErr != nil {
			return findErr
		}

		if err := m.store.ResolveIncident(ctx, openInc.ID, now); err != nil {
			return err
		}
		openInc.Status = "resolved"
		openInc.ResolvedAt = &now
		if m.broker != nil {
			m.broker.Publish("incident.updated", openInc)
		}
		if m.notifier != nil {
			_ = m.notifier.Notify(ctx, AlertEvent{
				Kind:       "incident.resolved",
				Severity:   "info",
				Title:      fmt.Sprintf("%s recovered", svc.Name),
				Summary:    fmt.Sprintf("Incident %s auto-resolved after %d consecutive healthy checks.", openInc.Title, DefaultRecoveryThreshold),
				ServiceID:  svc.ID,
				NodeID:     svc.NodeID,
				IncidentID: openInc.ID,
				Status:     "resolved",
				OccurredAt: now,
			})
		}
	}
	return nil
}

func evaluateHostDimension(node store.NodeRecord, found bool, now time.Time, ttl time.Duration) string {
	if !found {
		return StatusUnhealthy
	}
	switch strings.ToLower(strings.TrimSpace(node.Status)) {
	case "online":
		if node.LastSeenAt != nil && now.Sub(*node.LastSeenAt) > ttl {
			return StatusDegraded
		}
		return StatusHealthy
	case "offline", "disconnected", "down":
		return StatusUnhealthy
	default:
		return StatusUnknown
	}
}

func (m *Manager) evaluateProcessDimension(ctx context.Context, svc store.ServiceRecord, node store.NodeRecord, hasNode bool, meta *ServiceMeta) string {
	if m.inspector != nil && hasNode && strings.EqualFold(node.Status, "online") {
		state, err := m.inspector.InspectService(ctx, svc.NodeID, svc)
		if err == nil {
			normalized := normalizeBinaryHealth(state)
			meta.ProcessState = normalized
			return normalized
		}
	}
	if meta.ProcessState != "" {
		return normalizeBinaryHealth(meta.ProcessState)
	}
	if hasNode && meta.ProcessName != "" {
		for eng, ok := range node.Telemetry.Engines {
			if strings.EqualFold(string(eng), meta.ProcessName) {
				if ok {
					return StatusHealthy
				}
				return StatusUnhealthy
			}
		}
	}
	return StatusUnknown
}

func (m *Manager) evaluateApplicationDimension(ctx context.Context, svc store.ServiceRecord) (status string, code int, latencyMs int64, errMsg string) {
	kind := strings.ToLower(strings.TrimSpace(svc.Kind))
	target := strings.TrimSpace(svc.Target)

	switch {
	case kind == "http" || kind == "https" || strings.HasPrefix(strings.ToLower(target), "http://") || strings.HasPrefix(strings.ToLower(target), "https://"):
		return m.probeHTTP(ctx, target)
	case kind == "tcp":
		return m.probeTCP(ctx, target)
	default:
		return StatusUnknown, 0, 0, ""
	}
}

func (m *Manager) probeHTTP(ctx context.Context, targetURL string) (status string, code int, latencyMs int64, errMsg string) {
	client, allowPrivate := m.probeConfigSnapshot()
	if _, err := ValidateProbeURL(targetURL, allowPrivate); err != nil {
		return StatusUnhealthy, 0, 0, err.Error()
	}

	probeCtx, cancel := context.WithTimeout(ctx, m.probeTimeout)
	defer cancel()

	req, err := http.NewRequestWithContext(probeCtx, http.MethodGet, targetURL, nil)
	if err != nil {
		return StatusUnhealthy, 0, 0, err.Error()
	}
	req.Header.Set("User-Agent", "AgentFleet-Monitor/1.0")

	start := time.Now()
	resp, err := client.Do(req)
	latencyMs = time.Since(start).Milliseconds()
	if err != nil {
		return StatusUnhealthy, 0, latencyMs, err.Error()
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))

	code = resp.StatusCode
	if code >= 200 && code < 400 {
		return StatusHealthy, code, latencyMs, ""
	}
	return StatusUnhealthy, code, latencyMs, fmt.Sprintf("http status %d", code)
}

func (m *Manager) probeTCP(ctx context.Context, target string) (status string, code int, latencyMs int64, errMsg string) {
	_, allowPrivate := m.probeConfigSnapshot()
	hostPort, err := ValidateProbeHostPort(target, allowPrivate)
	if err != nil {
		return StatusUnhealthy, 0, 0, err.Error()
	}

	dialer := newSafeDialer(m.probeTimeout, allowPrivate)
	start := time.Now()
	conn, err := dialer.DialContext(ctx, "tcp", hostPort)
	latencyMs = time.Since(start).Milliseconds()
	if err != nil {
		return StatusUnhealthy, 0, latencyMs, err.Error()
	}
	_ = conn.Close()
	return StatusHealthy, 0, latencyMs, ""
}

func (m *Manager) evaluateExternalDimension(
	ctx context.Context,
	svc store.ServiceRecord,
	node store.NodeRecord,
	hasNode bool,
	meta ServiceMeta,
	komari *KomariSummary,
) string {
	if strings.TrimSpace(meta.ExternalURL) != "" {
		st, _, _, _ := m.probeHTTP(ctx, meta.ExternalURL)
		return st
	}
	if komari != nil && komari.Enabled {
		for _, kn := range komari.Nodes {
			if matchKomariNode(kn, svc, node, hasNode, meta) {
				if kn.Online {
					return StatusHealthy
				}
				return StatusUnhealthy
			}
		}
	}
	return StatusUnknown
}

func matchKomariNode(kn KomariNode, svc store.ServiceRecord, node store.NodeRecord, hasNode bool, meta ServiceMeta) bool {
	if meta.KomariNode != "" {
		return strings.EqualFold(kn.Name, meta.KomariNode) || strings.EqualFold(kn.UUID, meta.KomariNode)
	}
	if !hasNode {
		return strings.EqualFold(kn.Name, svc.Name)
	}
	candidates := []string{node.ID, node.Name, node.Telemetry.Hostname}
	for _, c := range candidates {
		if c != "" && (strings.EqualFold(kn.Name, c) || strings.EqualFold(kn.UUID, c)) {
			return true
		}
	}
	return false
}

func aggregateDimensions(d Dimensions) string {
	if d.HostReachability == StatusUnhealthy || d.ProcessState == StatusUnhealthy || d.ApplicationHealth == StatusUnhealthy {
		return StatusUnhealthy
	}
	if d.HostReachability == StatusDegraded {
		return StatusDegraded
	}
	if d.ExternalAvailability == StatusUnhealthy {
		if d.ApplicationHealth == StatusHealthy || d.ProcessState == StatusHealthy {
			return StatusDegraded
		}
		return StatusUnhealthy
	}
	if d.HostReachability == StatusHealthy ||
		d.ProcessState == StatusHealthy ||
		d.ApplicationHealth == StatusHealthy ||
		d.ExternalAvailability == StatusHealthy {
		return StatusHealthy
	}
	return StatusUnknown
}

func normalizeBinaryHealth(s string) string {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case StatusHealthy, "running", "active", "up", "ok":
		return StatusHealthy
	case StatusUnhealthy, "down", "failed", "stopped", "dead", "error":
		return StatusUnhealthy
	default:
		return StatusUnknown
	}
}

func parseServiceMeta(raw json.RawMessage) ServiceMeta {
	if len(raw) == 0 {
		return ServiceMeta{}
	}
	var meta ServiceMeta
	_ = json.Unmarshal(raw, &meta)
	return meta
}

func buildIncidentSummary(dims Dimensions, probeErr string) string {
	parts := []string{
		fmt.Sprintf("host=%s", dims.HostReachability),
		fmt.Sprintf("process=%s", dims.ProcessState),
		fmt.Sprintf("app=%s", dims.ApplicationHealth),
		fmt.Sprintf("external=%s", dims.ExternalAvailability),
	}
	if probeErr != "" {
		parts = append(parts, "err="+probeErr)
	}
	return strings.Join(parts, " ")
}
