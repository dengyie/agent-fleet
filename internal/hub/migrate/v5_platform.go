package migrate

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func migratePlatformMemories(ctx context.Context, db *sql.DB, st *store.Store, report *V5Report) error {
	existingKeys := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListMemories(ctx, "", "", "")
		if err != nil {
			return fmt.Errorf("list existing v6 memories: %w", err)
		}
		for _, m := range existing {
			existingKeys[memoryKey(m.Scope, m.ScopeID, m.Key)] = true
		}
	}

	foundAnyTable := false

	if has, err := tableExists(ctx, db, "platform_memory_items"); err != nil {
		return fmt.Errorf("inspect platform_memory_items: %w", err)
	} else if has {
		foundAnyTable = true
		if err := migrateMemoryItemsTable(ctx, db, st, existingKeys, report); err != nil {
			return err
		}
	}

	if has, err := tableExists(ctx, db, "memories"); err != nil {
		return fmt.Errorf("inspect memories: %w", err)
	} else if has {
		foundAnyTable = true
		if err := migrateLegacyMemoriesTable(ctx, db, st, existingKeys, report); err != nil {
			return err
		}
	}

	if has, err := tableExists(ctx, db, "workspaces"); err != nil {
		return fmt.Errorf("inspect workspaces: %w", err)
	} else if has {
		foundAnyTable = true
		if err := migrateWorkspacesAsMemories(ctx, db, st, existingKeys, report); err != nil {
			return err
		}
	}

	if !foundAnyTable {
		report.Warnings = append(report.Warnings, "platform.db missing optional memory/workspace tables")
	}
	return nil
}

func migrateMemoryItemsTable(ctx context.Context, db *sql.DB, st *store.Store, existingKeys map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "platform_memory_items")
	if err != nil {
		return fmt.Errorf("inspect platform_memory_items columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "memory_id"),
		colOrEmpty(cols, "kind"),
		colOrEmpty(cols, "title"),
		colOrEmpty(cols, "content"),
		colOrDefault(cols, "tags", "'[]'"),
		colOrDefault(cols, "created_at", "0"),
		colOrDefault(cols, "updated_at", "0"),
	}, ", ") + " FROM platform_memory_items ORDER BY owner_id, memory_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query platform_memory_items: %w", err)
	}
	defer rows.Close()

	usedKeys := make(map[string]bool)
	for k, v := range existingKeys {
		usedKeys[k] = v
	}

	for rows.Next() {
		var (
			ownerID, memID, kind, title, content, tagsRaw sql.NullString
			createdAt, updatedAt                          sql.NullFloat64
		)
		if err := rows.Scan(&ownerID, &memID, &kind, &title, &content, &tagsRaw, &createdAt, &updatedAt); err != nil {
			return fmt.Errorf("scan platform_memory_items: %w", err)
		}

		key := firstNonEmpty(title.String, memID.String)
		body := strings.TrimSpace(content.String)
		if key == "" || body == "" {
			continue
		}
		report.MemoriesFound++

		if report.DryRun {
			continue
		}

		mk := memoryKey("global", "", key)
		if existingKeys[mk] {
			continue
		}
		if usedKeys[mk] && strings.TrimSpace(ownerID.String) != "" {
			key = key + " (" + strings.TrimSpace(ownerID.String) + ")"
			mk = memoryKey("global", "", key)
			if existingKeys[mk] || usedKeys[mk] {
				continue
			}
		}
		usedKeys[mk] = true

		tags := parseStringSliceJSON(tagsRaw.String)
		if k := strings.TrimSpace(kind.String); k != "" && !containsString(tags, k) {
			tags = append(tags, k)
		}

		createdTime := unixFloatToTime(createdAt.Float64)
		updatedTime := unixFloatToTime(updatedAt.Float64)
		if updatedAt.Float64 <= 0 {
			updatedTime = createdTime
		}

		_, err := st.UpsertMemory(ctx, store.MemoryRecord{
			Scope:     "global",
			ScopeID:   "",
			Key:       key,
			Content:   body,
			Tags:      tags,
			CreatedAt: createdTime,
			UpdatedAt: updatedTime,
		})
		if err != nil {
			return fmt.Errorf("import memory %q: %w", key, err)
		}
		existingKeys[mk] = true
		report.MemoriesImported++
	}
	return rows.Err()
}

func migrateLegacyMemoriesTable(ctx context.Context, db *sql.DB, st *store.Store, existingKeys map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "memories")
	if err != nil {
		return fmt.Errorf("inspect memories columns: %w", err)
	}
	if !cols["key"] || !cols["content"] {
		return nil
	}
	tagsCol := "'[]'"
	if cols["tags_json"] {
		tagsCol = "tags_json"
	} else if cols["tags"] {
		tagsCol = "tags"
	}
	query := "SELECT " + strings.Join([]string{
		colOrDefault(cols, "scope", "'global'"),
		colOrEmpty(cols, "scope_id"),
		"key",
		"content",
		tagsCol,
	}, ", ") + " FROM memories ORDER BY rowid ASC"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query memories: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var scope, scopeID, key, content, tagsRaw sql.NullString
		if err := rows.Scan(&scope, &scopeID, &key, &content, &tagsRaw); err != nil {
			return fmt.Errorf("scan memory: %w", err)
		}
		k := strings.TrimSpace(key.String)
		body := strings.TrimSpace(content.String)
		if k == "" || body == "" {
			continue
		}
		sc := strings.TrimSpace(scope.String)
		if sc == "" {
			sc = "global"
		}
		scID := strings.TrimSpace(scopeID.String)
		report.MemoriesFound++

		if report.DryRun {
			continue
		}
		mk := memoryKey(sc, scID, k)
		if existingKeys[mk] {
			continue
		}
		if _, err := st.UpsertMemory(ctx, store.MemoryRecord{
			Scope:   sc,
			ScopeID: scID,
			Key:     k,
			Content: body,
			Tags:    parseStringSliceJSON(tagsRaw.String),
		}); err != nil {
			return fmt.Errorf("import legacy memory %q: %w", k, err)
		}
		existingKeys[mk] = true
		report.MemoriesImported++
	}
	return rows.Err()
}

func migrateWorkspacesAsMemories(ctx context.Context, db *sql.DB, st *store.Store, existingKeys map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "workspaces")
	if err != nil {
		return fmt.Errorf("inspect workspaces columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "workspace_id"),
		colOrEmpty(cols, "name"),
		colOrDefault(cols, "backend", "'directory'"),
		colOrEmpty(cols, "root_path"),
		colOrEmpty(cols, "default_node_id"),
		colOrDefault(cols, "enabled", "1"),
	}, ", ") + " FROM workspaces ORDER BY owner_id, workspace_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query workspaces: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			ownerID, wsID, name, backend, rootPath, defaultNodeID sql.NullString
			enabled                                               sql.NullInt64
		)
		if err := rows.Scan(&ownerID, &wsID, &name, &backend, &rootPath, &defaultNodeID, &enabled); err != nil {
			return fmt.Errorf("scan workspace: %w", err)
		}
		id := strings.TrimSpace(wsID.String)
		wsName := firstNonEmpty(name.String, id)
		if wsName == "" || strings.TrimSpace(rootPath.String) == "" {
			continue
		}
		report.MemoriesFound++

		if report.DryRun {
			continue
		}
		mk := memoryKey("workspace", id, wsName)
		if existingKeys[mk] {
			continue
		}

		isEnabled := !enabled.Valid || enabled.Int64 != 0
		content := fmt.Sprintf("backend=%s root_path=%s default_node_id=%s owner_id=%s enabled=%t",
			strings.TrimSpace(backend.String),
			strings.TrimSpace(rootPath.String),
			strings.TrimSpace(defaultNodeID.String),
			strings.TrimSpace(ownerID.String),
			isEnabled,
		)
		tags := []string{"workspace"}
		if b := strings.TrimSpace(backend.String); b != "" {
			tags = append(tags, b)
		}

		if _, err := st.UpsertMemory(ctx, store.MemoryRecord{
			Scope:   "workspace",
			ScopeID: id,
			Key:     wsName,
			Content: content,
			Tags:    tags,
		}); err != nil {
			return fmt.Errorf("import workspace %q as memory: %w", wsName, err)
		}
		existingKeys[mk] = true
		report.MemoriesImported++
	}
	return rows.Err()
}

func migratePlatformSchedules(ctx context.Context, db *sql.DB, st *store.Store, report *V5Report) error {
	existingByName := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListSchedules(ctx)
		if err != nil {
			return fmt.Errorf("list existing v6 schedules: %w", err)
		}
		for _, sch := range existing {
			existingByName[sch.Name] = true
		}
	}

	hasPlatformSched, err := tableExists(ctx, db, "platform_schedules")
	if err != nil {
		return fmt.Errorf("inspect platform_schedules: %w", err)
	}
	if hasPlatformSched {
		return migratePlatformSchedulesTable(ctx, db, st, existingByName, report)
	}

	hasLegacySched, err := tableExists(ctx, db, "schedules")
	if err != nil {
		return fmt.Errorf("inspect schedules: %w", err)
	}
	if hasLegacySched {
		return migrateLegacySchedulesTable(ctx, db, st, existingByName, report)
	}

	report.Warnings = append(report.Warnings, "platform.db missing optional schedule tables")
	return nil
}

func migratePlatformSchedulesTable(ctx context.Context, db *sql.DB, st *store.Store, existingByName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "platform_schedules")
	if err != nil {
		return fmt.Errorf("inspect platform_schedules columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "schedule_id"),
		colOrEmpty(cols, "name"),
		colOrEmpty(cols, "action"),
		colOrDefault(cols, "target", "'{}'"),
		colOrDefault(cols, "interval_s", "60"),
		colOrDefault(cols, "enabled", "1"),
		colOrNullFloat(cols, "last_run_at"),
		colOrNullFloat(cols, "next_run_at"),
		colOrDefault(cols, "updated_at", "0"),
	}, ", ") + " FROM platform_schedules ORDER BY owner_id, schedule_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query platform_schedules: %w", err)
	}
	defer rows.Close()

	usedNames := make(map[string]bool)
	for k, v := range existingByName {
		usedNames[k] = v
	}

	for rows.Next() {
		var (
			ownerID, schedID, name, action, targetRaw sql.NullString
			intervalS                                 sql.NullFloat64
			enabled                                   sql.NullInt64
			lastRunAt, nextRunAt                      sql.NullFloat64
			updatedAt                                 sql.NullFloat64
		)
		if err := rows.Scan(&ownerID, &schedID, &name, &action, &targetRaw, &intervalS, &enabled, &lastRunAt, &nextRunAt, &updatedAt); err != nil {
			return fmt.Errorf("scan platform_schedule: %w", err)
		}

		schedName := firstNonEmpty(name.String, schedID.String)
		if schedName == "" {
			continue
		}
		report.SchedulesFound++

		if report.DryRun {
			continue
		}
		if existingByName[schedName] {
			continue
		}
		if usedNames[schedName] && strings.TrimSpace(ownerID.String) != "" {
			schedName = schedName + " (" + strings.TrimSpace(ownerID.String) + ")"
			if existingByName[schedName] || usedNames[schedName] {
				continue
			}
		}
		usedNames[schedName] = true

		cronExpr := intervalToCron(intervalS.Float64)
		parsedCron, err := assistant.ParseCron(cronExpr)
		if err != nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("schedule %q invalid cron %q: %v", schedName, cronExpr, err))
			continue
		}

		v6Action := mapV5ScheduleAction(action.String)
		payloadMap := map[string]any{
			"v5_action": action.String,
		}
		if raw := strings.TrimSpace(targetRaw.String); raw != "" {
			var targetObj any
			if json.Unmarshal([]byte(raw), &targetObj) == nil {
				payloadMap["target"] = targetObj
			}
		}
		payloadBytes, _ := json.Marshal(payloadMap)

		var lastRunPtr *time.Time
		if lastRunAt.Valid && lastRunAt.Float64 > 0 {
			t := unixFloatToTime(lastRunAt.Float64)
			lastRunPtr = &t
		}
		var nextRunPtr *time.Time
		if nextRunAt.Valid && nextRunAt.Float64 > 0 {
			t := unixFloatToTime(nextRunAt.Float64)
			nextRunPtr = &t
		} else if next, err := parsedCron.NextRun(time.Now().UTC()); err == nil {
			nextRunPtr = &next
		}
		updated := unixFloatToTime(updatedAt.Float64)

		if _, err := st.CreateSchedule(ctx, store.ScheduleRecord{
			Name:      schedName,
			CronExpr:  cronExpr,
			Action:    v6Action,
			Payload:   payloadBytes,
			Enabled:   !enabled.Valid || enabled.Int64 != 0,
			LastRunAt: lastRunPtr,
			NextRunAt: nextRunPtr,
			CreatedAt: updated,
			UpdatedAt: updated,
		}); err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import schedule %q: %w", schedName, err)
		}
		existingByName[schedName] = true
		report.SchedulesImported++
	}
	return rows.Err()
}

func migrateLegacySchedulesTable(ctx context.Context, db *sql.DB, st *store.Store, existingByName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "schedules")
	if err != nil {
		return fmt.Errorf("inspect schedules columns: %w", err)
	}
	if !cols["name"] || !cols["cron_expr"] || !cols["action"] {
		return nil
	}
	payloadCol := "'{}'"
	if cols["payload_json"] {
		payloadCol = "payload_json"
	} else if cols["payload"] {
		payloadCol = "payload"
	}
	query := "SELECT " + strings.Join([]string{
		"name",
		"cron_expr",
		"action",
		payloadCol,
		colOrEmpty(cols, "node_id"),
		colOrDefault(cols, "enabled", "1"),
	}, ", ") + " FROM schedules ORDER BY rowid ASC"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query schedules: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			name, cronExpr, action, payload, nodeID sql.NullString
			enabled                                 sql.NullInt64
		)
		if err := rows.Scan(&name, &cronExpr, &action, &payload, &nodeID, &enabled); err != nil {
			return fmt.Errorf("scan schedule: %w", err)
		}
		schedName := strings.TrimSpace(name.String)
		cronStr := strings.TrimSpace(cronExpr.String)
		if schedName == "" || cronStr == "" {
			continue
		}
		report.SchedulesFound++
		if report.DryRun || existingByName[schedName] {
			continue
		}

		parsedCron, err := assistant.ParseCron(cronStr)
		if err != nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("schedule %q invalid cron %q: %v", schedName, cronStr, err))
			continue
		}
		next, _ := parsedCron.NextRun(time.Now().UTC())
		targetNode := strings.TrimSpace(nodeID.String)
		if targetNode != "" {
			if _, err := st.GetNode(ctx, targetNode); err != nil {
				targetNode = ""
			}
		}
		rawPayload := json.RawMessage("{}")
		if strings.TrimSpace(payload.String) != "" && json.Valid([]byte(payload.String)) {
			rawPayload = json.RawMessage(payload.String)
		}
		if _, err := st.CreateSchedule(ctx, store.ScheduleRecord{
			Name:      schedName,
			CronExpr:  cronStr,
			Action:    mapV5ScheduleAction(action.String),
			Payload:   rawPayload,
			NodeID:    targetNode,
			Enabled:   !enabled.Valid || enabled.Int64 != 0,
			NextRunAt: &next,
		}); err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import legacy schedule %q: %w", schedName, err)
		}
		existingByName[schedName] = true
		report.SchedulesImported++
	}
	return rows.Err()
}

func migratePlatformServices(ctx context.Context, db *sql.DB, st *store.Store, report *V5Report) error {
	if !report.DryRun {
		if err := importPlatformNodes(ctx, db, st); err != nil {
			return err
		}
	}

	existingByID := make(map[string]bool)
	existingByNodeName := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListServices(ctx, "")
		if err != nil {
			return fmt.Errorf("list existing v6 services: %w", err)
		}
		for _, svc := range existing {
			existingByID[svc.ID] = true
			existingByNodeName[svc.NodeID+"\x00"+svc.Name] = true
		}
	}

	hasServiceDefs, err := tableExists(ctx, db, "service_definitions")
	if err != nil {
		return fmt.Errorf("inspect service_definitions: %w", err)
	}
	if hasServiceDefs {
		return migrateServiceDefinitionsTable(ctx, db, st, existingByID, existingByNodeName, report)
	}

	hasLegacyServices, err := tableExists(ctx, db, "services")
	if err != nil {
		return fmt.Errorf("inspect services: %w", err)
	}
	if hasLegacyServices {
		return migrateLegacyServicesTable(ctx, db, st, existingByID, existingByNodeName, report)
	}

	report.Warnings = append(report.Warnings, "platform.db missing optional service tables")
	return nil
}

func importPlatformNodes(ctx context.Context, db *sql.DB, st *store.Store) error {
	hasNodes, err := tableExists(ctx, db, "nodes")
	if err != nil || !hasNodes {
		return err
	}
	cols, err := tableColumns(ctx, db, "nodes")
	if err != nil {
		return err
	}
	if !cols["node_id"] {
		return nil
	}
	query := "SELECT " + strings.Join([]string{
		"node_id",
		colOrEmpty(cols, "label"),
		colOrDefault(cols, "status", "'offline'"),
		colOrNullFloat(cols, "last_seen_at"),
	}, ", ") + " FROM nodes ORDER BY node_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query platform.db nodes: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			nodeID, label, status sql.NullString
			lastSeen              sql.NullFloat64
		)
		if err := rows.Scan(&nodeID, &label, &status, &lastSeen); err != nil {
			return fmt.Errorf("scan platform.db node: %w", err)
		}
		nid := strings.TrimSpace(nodeID.String)
		if nid == "" {
			continue
		}
		if _, err := st.GetNode(ctx, nid); err == nil {
			continue
		} else if !errors.Is(err, store.ErrNotFound) {
			return err
		}
		name := firstNonEmpty(label.String, nid)
		if _, err := st.GetNodeByName(ctx, name); err == nil {
			name = nid
		}
		var seenPtr *time.Time
		if lastSeen.Valid && lastSeen.Float64 > 0 {
			t := unixFloatToTime(lastSeen.Float64)
			seenPtr = &t
		}
		nodeStatus := strings.ToLower(strings.TrimSpace(status.String))
		if nodeStatus == "" || nodeStatus == "unknown" {
			nodeStatus = "offline"
		}
		if _, err := st.UpsertNode(ctx, store.NodeRecord{
			ID:         nid,
			Name:       name,
			PublicKey:  placeholderPublicKey,
			Status:     nodeStatus,
			LastSeenAt: seenPtr,
		}); err != nil && !errors.Is(err, store.ErrConflict) {
			return fmt.Errorf("import platform node %q: %w", nid, err)
		}
	}
	return rows.Err()
}

func ensureNodeForService(ctx context.Context, st *store.Store, nodeID string, report *V5Report) (string, error) {
	if _, err := st.GetNode(ctx, nodeID); err == nil {
		return nodeID, nil
	} else if !errors.Is(err, store.ErrNotFound) {
		return "", err
	}
	if existing, err := st.GetNodeByName(ctx, nodeID); err == nil {
		return existing.ID, nil
	} else if !errors.Is(err, store.ErrNotFound) {
		return "", err
	}

	report.Warnings = append(report.Warnings, fmt.Sprintf("created placeholder node %q for migrated service", nodeID))
	created, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        nodeID,
		Name:      nodeID,
		PublicKey: placeholderPublicKey,
		Status:    "offline",
	})
	if err != nil {
		return "", fmt.Errorf("create placeholder node %q: %w", nodeID, err)
	}
	return created.ID, nil
}

func migrateServiceDefinitionsTable(ctx context.Context, db *sql.DB, st *store.Store, existingByID, existingByNodeName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "service_definitions")
	if err != nil {
		return fmt.Errorf("inspect service_definitions columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "service_id"),
		colOrEmpty(cols, "node_id"),
		colOrEmpty(cols, "name"),
		colOrDefault(cols, "adapter", "'http'"),
		colOrEmpty(cols, "target_alias"),
		colOrDefault(cols, "checks", "'{}'"),
		colOrDefault(cols, "allowed_actions", "'[]'"),
		colOrDefault(cols, "updated_at", "0"),
	}, ", ") + " FROM service_definitions ORDER BY owner_id, service_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query service_definitions: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			svcID, nodeID, name, adapter, targetAlias, checksRaw, actionsRaw sql.NullString
			updatedAt                                                        sql.NullFloat64
		)
		if err := rows.Scan(&svcID, &nodeID, &name, &adapter, &targetAlias, &checksRaw, &actionsRaw, &updatedAt); err != nil {
			return fmt.Errorf("scan service_definition: %w", err)
		}

		sid := strings.TrimSpace(svcID.String)
		nid := strings.TrimSpace(nodeID.String)
		svcName := firstNonEmpty(name.String, sid)
		kind := strings.ToLower(strings.TrimSpace(adapter.String))
		if kind == "" {
			kind = "http"
		}

		checksMap := make(map[string]any)
		if raw := strings.TrimSpace(checksRaw.String); raw != "" {
			_ = json.Unmarshal([]byte(raw), &checksMap)
		}
		target := resolveV5ServiceTarget(kind, targetAlias.String, checksMap)
		if nid == "" || svcName == "" || target == "" {
			report.Warnings = append(report.Warnings, fmt.Sprintf("skipped v5 service %q missing node_id, name, or target", sid))
			continue
		}
		report.ServicesFound++

		if report.DryRun {
			continue
		}

		resolvedNodeID, err := ensureNodeForService(ctx, st, nid, report)
		if err != nil {
			return err
		}
		if (sid != "" && existingByID[sid]) || existingByNodeName[resolvedNodeID+"\x00"+svcName] {
			continue
		}

		meta := map[string]any{}
		if kind == "http" && strings.HasPrefix(strings.ToLower(target), "http") {
			meta["external_url"] = target
		} else if kind == "systemd" || kind == "supervisor" || kind == "docker" {
			meta["process_name"] = strings.TrimSpace(targetAlias.String)
		}
		if len(checksMap) > 0 {
			meta["v5_checks"] = checksMap
		}
		if actions := parseStringSliceJSON(actionsRaw.String); len(actions) > 0 {
			meta["v5_allowed_actions"] = actions
		}
		metaBytes, _ := json.Marshal(meta)
		updated := unixFloatToTime(updatedAt.Float64)

		saved, err := st.UpsertService(ctx, store.ServiceRecord{
			ID:        sid,
			NodeID:    resolvedNodeID,
			Name:      svcName,
			Kind:      kind,
			Target:    target,
			Status:    "unknown",
			MetaJSON:  metaBytes,
			CreatedAt: updated,
			UpdatedAt: updated,
		})
		if err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import service %q: %w", svcName, err)
		}
		existingByID[saved.ID] = true
		existingByNodeName[saved.NodeID+"\x00"+saved.Name] = true
		report.ServicesImported++
	}
	return rows.Err()
}

func migrateLegacyServicesTable(ctx context.Context, db *sql.DB, st *store.Store, existingByID, existingByNodeName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "services")
	if err != nil {
		return fmt.Errorf("inspect services columns: %w", err)
	}
	if !cols["node_id"] || !cols["name"] || !cols["target"] {
		return nil
	}
	metaCol := "'{}'"
	if cols["meta_json"] {
		metaCol = "meta_json"
	} else if cols["meta"] {
		metaCol = "meta"
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "id"),
		"node_id",
		"name",
		colOrDefault(cols, "kind", "'http'"),
		"target",
		metaCol,
	}, ", ") + " FROM services ORDER BY rowid ASC"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query services: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var id, nodeID, name, kind, target, meta sql.NullString
		if err := rows.Scan(&id, &nodeID, &name, &kind, &target, &meta); err != nil {
			return fmt.Errorf("scan service: %w", err)
		}
		sid := strings.TrimSpace(id.String)
		nid := strings.TrimSpace(nodeID.String)
		svcName := strings.TrimSpace(name.String)
		svcTarget := strings.TrimSpace(target.String)
		if nid == "" || svcName == "" || svcTarget == "" {
			continue
		}
		report.ServicesFound++
		if report.DryRun {
			continue
		}
		resolvedNodeID, err := ensureNodeForService(ctx, st, nid, report)
		if err != nil {
			return err
		}
		if (sid != "" && existingByID[sid]) || existingByNodeName[resolvedNodeID+"\x00"+svcName] {
			continue
		}
		metaBytes := json.RawMessage("{}")
		if strings.TrimSpace(meta.String) != "" && json.Valid([]byte(meta.String)) {
			metaBytes = json.RawMessage(meta.String)
		}
		saved, err := st.UpsertService(ctx, store.ServiceRecord{
			ID:       sid,
			NodeID:   resolvedNodeID,
			Name:     svcName,
			Kind:     firstNonEmpty(kind.String, "http"),
			Target:   svcTarget,
			Status:   "unknown",
			MetaJSON: metaBytes,
		})
		if err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import legacy service %q: %w", svcName, err)
		}
		existingByID[saved.ID] = true
		existingByNodeName[saved.NodeID+"\x00"+saved.Name] = true
		report.ServicesImported++
	}
	return rows.Err()
}

func migratePlatformSettings(ctx context.Context, db *sql.DB, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	hasSettings, err := tableExists(ctx, db, "settings")
	if err != nil || !hasSettings {
		return err
	}
	if report.DryRun {
		return nil
	}
	rows, err := db.QueryContext(ctx, `SELECT key, value FROM settings`)
	if err != nil {
		// Different column names in custom settings tables should not abort migration.
		report.Warnings = append(report.Warnings, fmt.Sprintf("skipped platform.db settings table: %v", err))
		return nil
	}
	defer rows.Close()

	kv := make(map[string]string)
	for rows.Next() {
		var k, v sql.NullString
		if scanErr := rows.Scan(&k, &v); scanErr == nil {
			kv[strings.TrimSpace(k.String)] = strings.TrimSpace(v.String)
		}
	}
	if rawKomari, ok := kv[monitor.SettingsKeyKomari]; ok && rawKomari != "" {
		var cfg monitor.KomariConfig
		if json.Unmarshal([]byte(rawKomari), &cfg) == nil {
			existing, err := monitor.LoadKomariConfig(ctx, st, kr)
			if err == nil && !existing.Enabled && existing.BaseURL == "" {
				if saveErr := monitor.SaveKomariConfig(ctx, st, kr, cfg); saveErr != nil {
					return saveErr
				}
			}
		}
	}
	if rawNotif, ok := kv[monitor.SettingsKeyNotifications]; ok && rawNotif != "" {
		var cfg monitor.NotificationSettings
		if json.Unmarshal([]byte(rawNotif), &cfg) == nil {
			existing, err := monitor.LoadNotificationSettings(ctx, st, kr)
			if err == nil && existing.TelegramBotToken == "" && existing.WebhookURL == "" {
				if saveErr := monitor.SaveNotificationSettings(ctx, st, kr, cfg); saveErr != nil {
					return saveErr
				}
			}
		}
	}
	return nil
}

func migrateGateSettings(ctx context.Context, v5Dir string, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	confPath := findFirstFile(v5Dir,
		"fleet-gates.conf",
		filepath.Join("var", "fleet-gates.conf"),
		filepath.Join("data", "fleet-gates.conf"),
		filepath.Join("config", "fleet-gates.conf"),
	)
	if confPath == "" || report.DryRun {
		return nil
	}

	vals, err := parseEnvConfFile(confPath)
	if err != nil {
		report.Warnings = append(report.Warnings, fmt.Sprintf("failed to parse %s: %v", confPath, err))
		return nil
	}

	komariEnabled := vals["AGENT_FLEET_KOMARI_ENABLED"] == "1" || strings.EqualFold(vals["AGENT_FLEET_KOMARI_ENABLED"], "true")
	komariURL := strings.TrimRight(strings.TrimSpace(vals["AGENT_FLEET_KOMARI_BASE_URL"]), "/")
	if komariEnabled || komariURL != "" {
		existing, err := monitor.LoadKomariConfig(ctx, st, kr)
		if err == nil && !existing.Enabled && existing.BaseURL == "" {
			if err := monitor.SaveKomariConfig(ctx, st, kr, monitor.KomariConfig{
				Enabled: komariEnabled,
				BaseURL: komariURL,
			}); err != nil {
				return fmt.Errorf("save migrated komari config: %w", err)
			}
		}
	}
	return nil
}
