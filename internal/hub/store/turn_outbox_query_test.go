package store

import (
	"context"
	"fmt"
	"strings"
	"testing"
)

func TestListPendingTurnResultsQueryUsesPartialIndex(t *testing.T) {
	s := openTestStore(t)
	rows, err := s.reader.QueryContext(context.Background(), "EXPLAIN QUERY PLAN "+fmt.Sprintf(listPendingTurnResultsQuery, "id"), "2000-01-01T00:00:00.000000000Z")
	if err != nil {
		t.Fatalf("explain pending turn query: %v", err)
	}
	defer rows.Close()

	var plan strings.Builder
	for rows.Next() {
		var id, parent int
		var unused int
		var detail string
		if err := rows.Scan(&id, &parent, &unused, &detail); err != nil {
			t.Fatalf("scan query plan: %v", err)
		}
		plan.WriteString(detail)
		plan.WriteByte('\n')
	}
	if err := rows.Err(); err != nil {
		t.Fatalf("read query plan: %v", err)
	}
	if !strings.Contains(plan.String(), "idx_turn_results_pending_event") {
		t.Fatalf("pending turn recovery must use its partial index, query plan:\n%s", plan.String())
	}
}
