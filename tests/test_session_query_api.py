"""HTTP contract tests for the session Operator query API (Task 6).

Covers:
- GET /api/sessions (list), GET /api/sessions/<id>, GET
  /api/sessions/<id>/events, GET /api/sessions/<id>/policy-signals
- Operator 401 without identity; foreign-header (ingest/runner) no-dev-fallback;
- Runner denial on session query routes;
- bounded error body (404 not_found, invalid_session_id);
- public DTO allowlist (managed/unmanaged, capture_quality, control_capability);
- no raw transcript appears in redacted event responses;
- event stream ordering and limit;
- v1 adapter equivalence (no supervisor route).
"""
import tempfile
import unittest
from pathlib import Path

from hub.bootstrap import create_app
from hub.config import FleetConfig
from support.hub_env import HubStores


def _event(seq, session_id="sess_q_1", kind="user_message",
           text="hello", event_id=None, machine="mac-q-1",
           stream="stream_q_1", group="grp_q_1", attempt="att_q_1",
           emitted="2026-08-26T00:00:00Z", quality="structured"):
    evt = {
        "schema_version": 1,
        "event_id": event_id or f"evt_q_{seq:03d}",
        "stream_id": stream,
        "machine_id": machine,
        "session_id": session_id,
        "attempt_id": attempt,
        "process_group_id": group,
        "sequence": seq,
        "kind": kind,
        "capture_quality": quality,
        "source": "bridge",
        "emitted_at": emitted,
    }
    if kind in ("user_message", "assistant_message", "source_record"):
        evt["payload"] = {"text": text, "is_complete": True}
    elif kind == "session_start":
        evt["payload"] = {"agent_family": "codex", "adapter": "codex_stream"}
    elif kind == "tool_call":
        evt["payload"] = {"tool_name": "bash", "call_id": "call_1",
                          "arguments": "ls -la", "result": "",
                          "status": "ok", "digest": "d1"}
    return evt


def _key():
    return b"\xb1\xc2\xd3\xe4\xf5\x06\x17\x28\x39\x4a\x5b\x6c\x7d\x8e\x9f\xa0" \
           b"\x01\x12\x23\x34\x45\x56\x67\x78\x89\x9a\xab\xbc\xcd\xde\xef\x01"


def _config(root, dev_operator="op@example.com", **paths):
    return FleetConfig.from_root(
        root,
        ingest_token="ingest-secret",
        dev_operator=dev_operator,
        runner_credentials=None,
        project_whitelist={"mac-q-1": ["agent-fleet"]},
        session_repositories_enabled=True,
        session_db=root / "var" / "sessions" / "meta.db",
        session_transcript_root=root / "var" / "sessions" / "transcripts",
        session_encryption_raw=_key(),
        **paths,
    )


class SessionQueryTestBase(unittest.TestCase):
    dev_operator = "op@example.com"

    def setUp(self):
        self.temp_dir = Path(tempfile.mkdtemp())
        self.hub = HubStores(self.temp_dir)
        self.hub.store.save_snapshot("mac-q-1", {
            "machine": "mac-q-1", "source": "ingest", "reachable": True,
            "agents": {}, "system": {},
        })
        self.app = create_app(_config(self.temp_dir, self.dev_operator, **self.hub.paths()))
        self.client = self.app.test_client()
        self._seed()

    def _seed(self):
        # Seeding uses the ingest surface (Observe domain) - no operator
        # identity needed.  ``sess_q_1`` gets a bounded event stream; ``sess_q_2``
        # carries a policy signal index.
        for evt in (_event(1), _event(2, text="second message"),
                    _event(3, kind="session_start"),
                    _event(4, kind="tool_call"),
                    _event(1, session_id="sess_q_2", kind="session_start")):
            resp = self.client.post(
                "/api/session-events", json=[evt],
                headers={"X-Agent-Fleet-Token": "ingest-secret"})
            assert resp.status_code == 200, (evt.get("event_id"), resp.get_json())
        from hub.infrastructure.transcript_repository import TranscriptRepository
        tr = TranscriptRepository(
            self.temp_dir / "var" / "sessions" / "transcripts", key=_key())
        tr.append_policy_signal("sess_q_2", "warn", "llm_uncertain")
        tr.append_policy_signal("sess_q_2", "info", "supervisor_orphan")

class SessionQueryAuthTests(SessionQueryTestBase):
    dev_operator = None  # no DEV fallback: all session queries require identity

    def test_list_sessions_requires_operator(self):
        resp = self.client.get("/api/sessions")
        self.assertEqual(resp.status_code, 401)

    def test_foreign_ingest_header_no_dev_fallback(self):
        resp = self.client.get(
            "/api/sessions",
            headers={"X-Agent-Fleet-Token": "ingest-secret"})
        self.assertEqual(resp.status_code, 401)

    def test_runner_header_no_dev_fallback(self):
        resp = self.client.get(
            "/api/sessions",
            headers={"X-Runner-Credential": "mac-q-1:runner-secret"})
        self.assertEqual(resp.status_code, 401)

    def test_events_endpoint_requires_operator(self):
        resp = self.client.get("/api/sessions/sess_q_1/events")
        self.assertEqual(resp.status_code, 401)

    def test_policy_signals_requires_operator(self):
        resp = self.client.get("/api/sessions/sess_q_2/policy-signals")
        self.assertEqual(resp.status_code, 401)

    def test_node_credentials_cannot_read_policy_diagnostics(self):
        from unittest.mock import patch
        repository = self.app.extensions["fleet"]["services"]["sessions"].transcript_repo
        with patch.object(repository, "read_policy_signals",
                          side_effect=AssertionError("unauthorized repository access")):
            for prefix in ("/api", "/api/v1"):
                for headers in ({"X-Agent-Fleet-Token": "ingest-secret"},
                                {"X-Runner-Credential": "mac-q-1:runner-secret"}):
                    with self.subTest(prefix=prefix, headers=headers):
                        resp = self.client.get(prefix + "/sessions/sess_q_2/policy-signals",
                                               headers=headers)
                        self.assertEqual(resp.status_code, 401)

    def test_operator_header_grants_access(self):
        resp = self.client.get(
            "/api/sessions",
            headers={"Cf-Access-Authenticated-User-Email": "op@example.com"})
        self.assertEqual(resp.status_code, 200)


class SessionQueryDtoTests(SessionQueryTestBase):
    def test_list_sessions_succeeds_and_maps_dto(self):
        resp = self.client.get("/api/sessions")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertIn("sessions", body)
        ids = {s.get("session_id") for s in body["sessions"]}
        self.assertIn("sess_q_1", ids)
        self.assertIn("sess_q_2", ids)

    def test_list_public_dto_allowlist(self):
        body = self.client.get("/api/sessions").get_json()
        session = next(s for s in body["sessions"]
                       if s.get("session_id") == "sess_q_1")
        self.assertNotIn("pid", session)
        self.assertNotIn("command", session)
        self.assertNotIn("token", session)
        self.assertNotIn("secret", session)
        self.assertNotIn("/", session.get("session_id", ""))
        self.assertNotIn("/", session.get("machine_id", ""))
        self.assertEqual(session["capture_quality"], "structured")
        self.assertEqual(session["control_capability"], "unavailable")
        self.assertEqual(session['allowed_actions'], [])  # Supervisor is disabled.

    def test_list_projects_native_display_metadata_only(self):
        metadata = _event(5, kind="session_metadata", event_id="evt_session_metadata")
        metadata["payload"] = {
            "title": "VM native session",
            "model": "model-x",
            "provider": "provider-y",
            "client_version": "client-1.2",
            "native_started_at": "2026-08-26T00:00:00Z",
            "cwd": "/private/workspace",
            "api_key": "never-return-this",
        }
        result = self.client.post(
            "/api/session-events", json=[metadata],
            headers={"X-Agent-Fleet-Token": "ingest-secret"})
        self.assertEqual(result.status_code, 200)
        sessions = self.client.get("/api/sessions").get_json()["sessions"]
        session = next(row for row in sessions if row["session_id"] == "sess_q_1")
        self.assertEqual(session["native_title"], "VM native session")
        self.assertEqual(session["model"], "model-x")
        self.assertEqual(session["provider"], "provider-y")
        self.assertEqual(session["client_version"], "client-1.2")
        self.assertEqual(session["native_started_at"], "2026-08-26T00:00:00Z")
        self.assertNotIn("cwd", session)
        self.assertNotIn("api_key", session)

    def test_native_titles_and_first_message_previews_are_redacted(self):
        title = _event(5, kind="session_metadata", session_id="sess_redacted_title",
                       event_id="evt_redacted_title")
        title["payload"] = {"title": "Review Bearer hunter2-secret-value"}
        preview = _event(1, session_id="sess_redacted_preview",
                         text="Inspect token=sk-abcdefghijklmnopqrstuvwxyz123456",
                         event_id="evt_redacted_preview")
        for event in (title, preview):
            response = self.client.post(
                "/api/session-events", json=[event],
                headers={"X-Agent-Fleet-Token": "ingest-secret"})
            self.assertEqual(response.status_code, 200)

        title_row = self.client.get("/api/sessions/sess_redacted_title").get_json()["session"]
        preview_row = self.client.get("/api/sessions/sess_redacted_preview").get_json()["session"]
        self.assertEqual(title_row["native_title"],
                         "Review Bearer [REDACTED:credential]")
        self.assertEqual(preview_row["title_preview"],
                         "Inspect token=[REDACTED:credential]")
        self.assertNotIn("hunter2-secret-value", str(title_row))
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", str(preview_row))

    def test_active_filter_excludes_terminal_and_idle_sessions(self):
        repo = self.app.extensions["fleet"]["services"]["sessions"].session_repo
        conn = repo._connect()
        try:
            conn.execute("UPDATE sessions SET status='closed' WHERE session_id=?",
                         ("sess_q_1",))
            conn.execute("UPDATE sessions SET status='idle' WHERE session_id=?",
                         ("sess_q_2",))
        finally:
            conn.close()
        resp = self.client.get(
            "/api/sessions?active=true",
            headers={"Cf-Access-Authenticated-User-Email": "op@example.com"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["sessions"], [])

    def test_detail_maps_public_dto(self):
        resp = self.client.get("/api/sessions/sess_q_1")
        self.assertEqual(resp.status_code, 200)
        session = resp.get_json()["session"]
        self.assertEqual(session["session_id"], "sess_q_1")
        self.assertEqual(session["machine_id"], "mac-q-1")
        self.assertTrue(session["managed"])
        self.assertEqual(session["control_capability"], "unavailable")
        self.assertEqual(session['allowed_actions'], [])

    def test_detail_404_bounded(self):
        resp = self.client.get("/api/sessions/no-such-session")
        self.assertEqual(resp.status_code, 404)
        body = resp.get_json()
        self.assertEqual(set(body), {"ok", "error", "detail", "request_id"})
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "session_not_found")
        text = " ".join(str(v) for v in body.values())
        self.assertNotIn("Traceback", text)
        self.assertNotIn("/", text)

    def test_events_endpoint_maps_bounded_dto(self):
        resp = self.client.get("/api/sessions/sess_q_1/events")
        self.assertEqual(resp.status_code, 200)
        events_ = resp.get_json()["events"]
        self.assertEqual(len(events_), 4)
        self.assertEqual([e["sequence"] for e in events_], [1, 2, 3, 4])
        self.assertEqual([e["kind"] for e in events_],
                         ["user_message", "user_message", "session_start",
                          "tool_call"])
        for ev in events_:
            self.assertIn("event_id", ev)
            self.assertIn("session_id", ev)
            self.assertIn("emitted_at", ev)
            self.assertNotIn("pid", ev)
            self.assertNotIn("command", ev)
            if "payload" in ev:
                for key in ev["payload"]:
                    self.assertNotIn(key, ("pid", "command", "token", "secret",
                                           "raw_output", "env", "cwd"))

    def test_events_limit_bounded(self):
        resp = self.client.get("/api/sessions/sess_q_1/events?limit=2")
        events_ = resp.get_json()["events"]
        self.assertLessEqual(len(events_), 2)

    def test_source_records_are_explicit_and_can_be_excluded_from_chat_reads(self):
        source = _event(5, kind="source_record", text="hidden reasoning sentinel",
                        event_id="evt_source_005")
        accepted = self.client.post(
            "/api/session-events", json=[source],
            headers={"X-Agent-Fleet-Token": "ingest-secret"})
        self.assertEqual(accepted.status_code, 200)

        default_page = self.client.get("/api/sessions/sess_q_1/events?tail=1")
        self.assertIn("source_record", [row["kind"]
                                         for row in default_page.get_json()["events"]])
        chat_page = self.client.get(
            "/api/sessions/sess_q_1/events?tail=1&include_source=0")
        self.assertEqual(chat_page.status_code, 200)
        events = chat_page.get_json()["events"]
        self.assertNotIn("source_record", [row["kind"] for row in events])
        self.assertNotIn("hidden reasoning sentinel", str(events))

        invalid = self.client.get(
            "/api/sessions/sess_q_1/events?include_source=maybe")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.get_json()["error"], "invalid_include_source")

    def test_corrupt_event_sequence_degrades_to_bounded_skeleton(self):
        service = self.app.extensions["fleet"]["services"]["sessions"]
        conn = service.transcript_repo._connect()
        try:
            conn.execute(
                "UPDATE redacted_events SET sequence=? WHERE event_id=?",
                ("not-a-number", "evt_q_001"))
        finally:
            conn.close()

        resp = self.client.get("/api/sessions/sess_q_1/events")

        self.assertEqual(resp.status_code, 200)
        rows = resp.get_json()["events"]
        corrupt = next(row for row in rows if row["event_id"] == "evt_q_001")
        self.assertEqual(corrupt["sequence"], 0)
        self.assertNotIn("payload", corrupt)

    def test_invalid_public_event_sequences_degrade_to_skeleton(self):
        service = self.app.extensions["fleet"]["services"]["sessions"]
        row = {
            "event_id": "evt_invalid_sequence",
            "stream_id": "stream_q_1",
            "machine_id": "mac-q-1",
            "session_id": "sess_q_1",
            "kind": "user_message",
            "capture_quality": "structured",
            "emitted_at": "2026-08-26T00:00:00Z",
            "payload": {"text": "not public on invalid sequence"},
        }
        for sequence in (True, -1, 1 << 63):
            with self.subTest(sequence=sequence):
                row["sequence"] = sequence
                result = service._public_event_row(row)
                self.assertEqual(result["sequence"], 0)
                self.assertNotIn("payload", result)

    def test_policy_signals_bounded(self):
        resp = self.client.get("/api/sessions/sess_q_2/policy-signals")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertIn("signals", body)
        self.assertEqual(body["scope"], "latest")
        self.assertEqual(body["limit"], 1000)
        reasons = [s.get("reason") for s in body["signals"]]
        self.assertIn("llm_uncertain", reasons)
        self.assertNotIn("password", str(body))
        self.assertNotIn("secret", str(body))

    def test_policy_signals_corrupt_database_returns_bounded_error(self):
        repository = self.app.extensions["fleet"]["services"]["sessions"].transcript_repo
        marker = b"private-diagnostic-database-content"
        repository.db_path.write_bytes(marker)
        for prefix in ("/api", "/api/v1"):
            with self.subTest(prefix=prefix):
                response = self.client.get(prefix + "/sessions/sess_q_2/policy-signals")
                self.assertEqual(response.status_code, 503)
                body = response.get_data(as_text=True)
                self.assertIn("session_unavailable", body)
                self.assertNotIn(marker.decode(), body)
                self.assertNotIn(str(repository.db_path), body)
        self.assertEqual(repository.db_path.read_bytes(), marker)

    def test_session_event_payload_is_passthrough(self):
        # Session query DTO keeps agent text; observation status stays metadata-only.
        evt = {"schema_version": 1, "event_id": "e_red_1",
               "stream_id": "stream_q_1", "machine_id": "mac-q-1",
               "session_id": "sess_q_3", "attempt_id": "att_q_1",
               "process_group_id": "grp_q_1", "sequence": 1,
               "kind": "user_message", "capture_quality": "structured",
               "source": "bridge", "emitted_at": "2026-08-26T00:00:00Z",
               "payload": {"text": "token=sk-ABCDEF", "is_complete": True}}
        self.client.post("/api/session-events", json=[evt],
                         headers={"X-Agent-Fleet-Token": "ingest-secret"})
        body = self.client.get("/api/sessions/sess_q_3/events").get_json()
        # 正文透传给 operator，但 token= 赋值属 secret 形态，入库前已脱敏。
        self.assertNotIn("sk-ABCDEF", str(body))
        self.assertIn("token=[REDACTED:credential]", str(body))

    def test_unmanaged_session_dto_best_effort(self):
        evt = _event(1, session_id="sess_unmanaged", group=None, attempt=None,
                     quality="best_effort", event_id="evt_unmanaged_1")
        evt = {k: v for k, v in evt.items() if k not in ("process_group_id",
                                                          "attempt_id")}
        self.client.post("/api/session-events", json=[evt],
                         headers={"X-Agent-Fleet-Token": "ingest-secret"})
        dto = self.client.get("/api/sessions/sess_unmanaged").get_json()["session"]
        self.assertFalse(dto["managed"])
        self.assertEqual(dto["capture_quality"], "best_effort")
        self.assertEqual(dto["control_capability"], "unavailable")


class SessionQueryV1Tests(SessionQueryTestBase):
    def test_v1_list_matches_old_shape(self):
        old = self.client.get("/api/sessions").get_json()
        new = self.client.get("/api/v1/sessions").get_json()
        self.assertEqual(set(old), set(new))
        self.assertEqual(
            [s.get("session_id") for s in old["sessions"]],
            [s.get("session_id") for s in new["sessions"]])

    def test_v1_detail_matches_old(self):
        old = self.client.get("/api/sessions/sess_q_1").get_json()
        new = self.client.get("/api/v1/sessions/sess_q_1").get_json()
        self.assertEqual(set(old), set(new))
        self.assertEqual(old["session"], new["session"])

    def test_v1_events_matches_old(self):
        old = self.client.get("/api/sessions/sess_q_1/events").get_json()
        new = self.client.get("/api/v1/sessions/sess_q_1/events").get_json()
        self.assertEqual(set(old), set(new))
        self.assertEqual(old["events"], new["events"])

    def test_v1_policy_signals_equivalent(self):
        old = self.client.get("/api/sessions/sess_q_2/policy-signals").get_json()
        new = self.client.get("/api/v1/sessions/sess_q_2/policy-signals").get_json()
        self.assertEqual(set(old), set(new))
        self.assertEqual(old["signals"], new["signals"])

    def test_v1_supervisor_route_absent(self):
        rules = {r.rule for r in self.app.url_map.iter_rules()}
        self.assertNotIn("/api/v1/supervisor/poll", rules)
        self.assertNotIn("/api/supervisor/poll", rules)
        self.assertNotIn("/api/v1/sessions/<session_id>/control", rules)
        self.assertNotIn("/api/sessions/<session_id>/control", rules)

    def test_v1_foreign_header_blocks_dev_fallback(self):
        client = self.app.test_client()
        resp = client.get(
            "/api/v1/sessions",
            headers={"X-Agent-Fleet-Token": "ingest-secret"})
        self.assertEqual(resp.status_code, 401)


if __name__ == "__main__":
    unittest.main()

class SessionPaginationTests(SessionQueryTestBase):
    def test_cursor_reads_later_events_without_repeating_first_page(self):
        first = self.client.get('/api/sessions/sess_q_1/events?limit=2').get_json()
        second = self.client.get('/api/sessions/sess_q_1/events', query_string={'limit': 2, 'after_cursor': first['next_cursor']}).get_json()
        self.assertEqual([e['sequence'] for e in first['events']], [1, 2])
        self.assertEqual([e['sequence'] for e in second['events']], [3, 4])
        empty = self.client.get('/api/sessions/sess_q_1/events', query_string={'after_cursor': second['next_cursor']}).get_json()
        self.assertEqual(empty['events'], [])
