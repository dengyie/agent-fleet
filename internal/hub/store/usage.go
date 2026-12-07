package store

import (
	"context"
	"fmt"
	"time"
)

// UsageBucket holds aggregated request, token, and cost metrics for a single grouping key.
type UsageBucket struct {
	Key       string  `json:"key"`
	Requests  int64   `json:"requests"`
	TokensIn  int64   `json:"tokens_in"`
	TokensOut int64   `json:"tokens_out"`
	CostUSD   float64 `json:"cost_usd"`
}

// UsageSummaryReport holds aggregated usage totals and dimensional breakdowns over a lookback window.
type UsageSummaryReport struct {
	Days           int           `json:"days"`
	TotalRequests  int64         `json:"total_requests"`
	TotalTokensIn  int64         `json:"total_tokens_in"`
	TotalTokensOut int64         `json:"total_tokens_out"`
	TotalCostUSD   float64       `json:"total_cost_usd"`
	ByDate         []UsageBucket `json:"by_date"`
	ByNode         []UsageBucket `json:"by_node"`
	ByProvider     []UsageBucket `json:"by_provider"`
	ByModel        []UsageBucket `json:"by_model"`
}

// GetUsageSummary aggregates usage_ledger rows from the trailing days window across totals, date, node, provider, and model.
func (s *Store) GetUsageSummary(ctx context.Context, days int) (UsageSummaryReport, error) {
	if days <= 0 {
		days = 30
	}
	cutoff := formatTime(time.Now().UTC().AddDate(0, 0, -days))

	report := UsageSummaryReport{Days: days}
	if err := s.reader.QueryRowContext(ctx,
		`SELECT COUNT(*), COALESCE(SUM(tokens_in), 0), COALESCE(SUM(tokens_out), 0), COALESCE(SUM(cost_usd), 0)
		 FROM usage_ledger
		 WHERE recorded_at >= ?`,
		cutoff,
	).Scan(&report.TotalRequests, &report.TotalTokensIn, &report.TotalTokensOut, &report.TotalCostUSD); err != nil {
		return UsageSummaryReport{}, fmt.Errorf("query usage totals: %w", err)
	}

	var err error
	if report.ByDate, err = s.queryUsageBuckets(ctx, "substr(recorded_at, 1, 10)", "bucket_key ASC", cutoff); err != nil {
		return UsageSummaryReport{}, fmt.Errorf("query usage by date: %w", err)
	}
	if report.ByNode, err = s.queryUsageBuckets(ctx, "COALESCE(node_id, '')", "cost_usd DESC, requests DESC, bucket_key ASC", cutoff); err != nil {
		return UsageSummaryReport{}, fmt.Errorf("query usage by node: %w", err)
	}
	if report.ByProvider, err = s.queryUsageBuckets(ctx, "provider", "cost_usd DESC, requests DESC, bucket_key ASC", cutoff); err != nil {
		return UsageSummaryReport{}, fmt.Errorf("query usage by provider: %w", err)
	}
	if report.ByModel, err = s.queryUsageBuckets(ctx, "model", "cost_usd DESC, requests DESC, bucket_key ASC", cutoff); err != nil {
		return UsageSummaryReport{}, fmt.Errorf("query usage by model: %w", err)
	}

	return report, nil
}

func (s *Store) queryUsageBuckets(ctx context.Context, groupExpr, orderExpr, cutoff string) ([]UsageBucket, error) {
	query := fmt.Sprintf(
		`SELECT %s AS bucket_key,
		        COUNT(*) AS requests,
		        COALESCE(SUM(tokens_in), 0) AS tokens_in,
		        COALESCE(SUM(tokens_out), 0) AS tokens_out,
		        COALESCE(SUM(cost_usd), 0) AS cost_usd
		 FROM usage_ledger
		 WHERE recorded_at >= ?
		 GROUP BY bucket_key
		 ORDER BY %s`,
		groupExpr, orderExpr,
	)

	rows, err := s.reader.QueryContext(ctx, query, cutoff)
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	out := []UsageBucket{}
	for rows.Next() {
		var b UsageBucket
		if err := rows.Scan(&b.Key, &b.Requests, &b.TokensIn, &b.TokensOut, &b.CostUSD); err != nil {
			return nil, err
		}
		out = append(out, b)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return out, nil
}
