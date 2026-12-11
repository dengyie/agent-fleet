package store

import "testing"

func TestBuildSQLiteDSNUsesDistinctAbsoluteFileURIs(t *testing.T) {
	query := "_pragma=foreign_keys(ON)"
	unix := buildSQLiteDSN("/tmp/agent-fleet/fleet.db", query)
	if unix != "file:///tmp/agent-fleet/fleet.db?"+query {
		t.Fatalf("unix sqlite DSN = %q", unix)
	}

	// Keep this Windows-shaped case platform independent so the URI contract is
	// tested on macOS/Linux before the Windows runner exercises the real driver.
	windows := buildSQLiteDSN("C:/Users/runner/AppData/Local/Temp/transcript_cache.db", query)
	want := "file:///C:/Users/runner/AppData/Local/Temp/transcript_cache.db?" + query
	if windows != want {
		t.Fatalf("Windows sqlite DSN = %q, want %q", windows, want)
	}
	if windows == buildSQLiteDSN("C:/Users/runner/AppData/Local/Temp/fleet.db", query) {
		t.Fatal("core and cache Windows paths unexpectedly alias")
	}
}
