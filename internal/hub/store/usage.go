package store

import (
	"context"
	"fmt"
	"sort"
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

// GetUsageSummary aggregates usage_ledger rows from the trailing days window in a single SQL scan.
func (s *Store) GetUsageSummary(ctx context.Context, days int) (UsageSummaryReport, error) {
	if days <= 0 {
		days = 30
	}
	cutoff := formatTime(time.Now().UTC().AddDate(0, 0, -days))

	rows, err := s.reader.QueryContext(ctx,
		`SELECT substr(recorded_at, 1, 10), COALESCE(node_id, ''), provider, model,
		        COUNT(*), COALESCE(SUM(tokens_in), 0), COALESCE(SUM(tokens_out), 0), COALESCE(SUM(cost_usd), 0)
		 FROM usage_ledger
		 WHERE recorded_at >= ?
		 GROUP BY 1, 2, 3, 4`,
		cutoff,
	)
	if err != nil {
		return UsageSummaryReport{}, fmt.Errorf("query usage summary: %w", err)
	}
	defer rows.Close()

	report := UsageSummaryReport{Days: days}
	byDate := make(map[string]*UsageBucket)
	byNode := make(map[string]*UsageBucket)
	byProvider := make(map[string]*UsageBucket)
	byModel := make(map[string]*UsageBucket)

	addBucket := func(m map[string]*UsageBucket, key string, req, inTok, outTok int64, cost float64) {
		b := m[key]
		if b == nil {
			b = &UsageBucket{Key: key}
			m[key] = b
		}
		b.Requests += req
		b.TokensIn += inTok
		b.TokensOut += outTok
		b.CostUSD += cost
	}

	for rows.Next() {
		var (
			date, node, provider, model string
			req, inTok, outTok          int64
			cost                        float64
		)
		if err := rows.Scan(&date, &node, &provider, &model, &req, &inTok, &outTok, &cost); err != nil {
			return UsageSummaryReport{}, fmt.Errorf("scan usage summary: %w", err)
		}
		report.TotalRequests += req
		report.TotalTokensIn += inTok
		report.TotalTokensOut += outTok
		report.TotalCostUSD += cost
		addBucket(byDate, date, req, inTok, outTok, cost)
		addBucket(byNode, node, req, inTok, outTok, cost)
		addBucket(byProvider, provider, req, inTok, outTok, cost)
		addBucket(byModel, model, req, inTok, outTok, cost)
	}
	if err := rows.Err(); err != nil {
		return UsageSummaryReport{}, fmt.Errorf("iterate usage summary: %w", err)
	}

	report.ByDate = flattenUsageBuckets(byDate, true)
	report.ByNode = flattenUsageBuckets(byNode, false)
	report.ByProvider = flattenUsageBuckets(byProvider, false)
	report.ByModel = flattenUsageBuckets(byModel, false)
	return report, nil
}

func flattenUsageBuckets(m map[string]*UsageBucket, sortByKeyAsc bool) []UsageBucket {
	out := make([]UsageBucket, 0, len(m))
	for _, b := range m {
		out = append(out, *b)
	}
	sort.Slice(out, func(i, j int) bool {
		if sortByKeyAsc {
			return out[i].Key < out[j].Key
		}
		if out[i].CostUSD != out[j].CostUSD {
			return out[i].CostUSD > out[j].CostUSD
		}
		if out[i].Requests != out[j].Requests {
			return out[i].Requests > out[j].Requests
		}
		return out[i].Key < out[j].Key
	})
	return out
}
