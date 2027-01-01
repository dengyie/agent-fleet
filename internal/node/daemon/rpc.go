package daemon

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func (d *Daemon) handleRPC(ctx context.Context, sc *sessionConn, frameID string, req protocol.RPCRequest) {
	var resp protocol.RPCResponse
	switch req.Method {
	case "ping":
		out, _ := json.Marshal(map[string]any{
			"pong":    true,
			"node_id": d.cfg.NodeID,
			"ts":      time.Now().UTC(),
		})
		resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
	case "session.read_history":
		hist, err := d.readHistory(ctx, req.Params)
		if err != nil {
			resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		} else {
			out, _ := json.Marshal(hist)
			resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
		}
	case "service.inspect":
		var args ServiceActionArgs
		if len(req.Params) > 0 {
			if err := json.Unmarshal(req.Params, &args); err != nil {
				resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
				break
			}
		}
		out, err := InspectService(ctx, args)
		if err != nil {
			resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		} else {
			resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
		}
	case "fs.list_dir":
		var args protocol.FSListDirRequest
		if len(req.Params) > 0 {
			if err := json.Unmarshal(req.Params, &args); err != nil {
				resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
				break
			}
		}
		res, err := agents.ListDir(d.cfg, args)
		if err != nil {
			resp = protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		} else {
			out, _ := json.Marshal(res)
			resp = protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
		}
	case "fs.search_files":
		resp = handleJSONRPC(req.Params, func(args protocol.FSSearchFilesRequest) (protocol.FSSearchFilesResponse, error) {
			return agents.SearchFiles(d.cfg, args)
		})
	case "git.status":
		resp = handleJSONRPC(req.Params, func(args protocol.GitStatusRequest) (protocol.GitStatusResponse, error) {
			return agents.GitStatus(ctx, d.cfg, args)
		})
	case "git.checkout":
		resp = handleJSONRPC(req.Params, func(args protocol.GitCheckoutRequest) (protocol.GitCheckoutResponse, error) {
			return agents.GitCheckout(ctx, d.cfg, args)
		})
	case "git.commit":
		resp = handleJSONRPC(req.Params, func(args protocol.GitCommitRequest) (protocol.GitCommitResponse, error) {
			return agents.GitCommit(ctx, d.cfg, args)
		})
	case "git.push":
		resp = handleJSONRPC(req.Params, func(args protocol.GitPushRequest) (protocol.GitPushResponse, error) {
			return agents.GitPush(ctx, d.cfg, args)
		})
	case "git.revert_checkpoint":
		resp = handleJSONRPC(req.Params, func(args protocol.GitRevertRequest) (protocol.GitRevertResponse, error) {
			return agents.RevertToCheckpoint(ctx, d.cfg, args.WorkDir, args.SessionID, args.TargetRef, args.ConfirmRevert)
		})
	case "session.cleanup_worktree":
		resp = handleJSONRPC(req.Params, func(args protocol.WorktreeCleanupRequest) (protocol.WorktreeCleanupResponse, error) {
			return agents.RemoveWorktree(ctx, d.cfg, args)
		})
	case "terminal.open":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalOpenRequest) (protocol.TerminalOpenResponse, error) {
			return d.termMgr.Open(ctx, args)
		})
	case "terminal.input":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalInputRequest) (map[string]any, error) {
			if err := d.termMgr.WriteInput(args.TerminalID, args.DataB64); err != nil {
				return nil, err
			}
			return map[string]any{"ok": true}, nil
		})
	case "terminal.resize":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalResizeRequest) (map[string]any, error) {
			if err := d.termMgr.Resize(args.TerminalID, args.Cols, args.Rows); err != nil {
				return nil, err
			}
			return map[string]any{"ok": true}, nil
		})
	case "terminal.close":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalCloseRequest) (map[string]any, error) {
			if err := d.termMgr.Close(args.TerminalID); err != nil {
				return nil, err
			}
			return map[string]any{"ok": true}, nil
		})
	case "terminal.snapshot":
		resp = handleJSONRPC(req.Params, func(args protocol.TerminalSnapshotRequest) (protocol.TerminalSnapshotResponse, error) {
			return d.termMgr.Snapshot(args.TerminalID)
		})
	default:
		resp = protocol.RPCResponse{
			OK:    false,
			Error: fmt.Sprintf("unsupported rpc method %q", req.Method),
		}
	}

	if err := sc.sendFrame(ctx, protocol.FrameRPCResponse, frameID, resp); err != nil {
		d.logger.Warn("failed to send rpc response", "method", req.Method, "err", err)
	}
}

func (d *Daemon) readHistory(ctx context.Context, raw json.RawMessage) (protocol.ReadHistoryResponse, error) {
	var req protocol.ReadHistoryRequest
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &req); err != nil {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("invalid read_history params: %w", err)
		}
	}
	if req.Engine == "" && strings.TrimSpace(req.NativeID) == "" {
		if req.Limit <= 0 {
			req.Limit = defaultHistLimit
		}
		if req.Limit > maxHistLimit {
			req.Limit = maxHistLimit
		}
		return protocol.ReadHistoryResponse{
			SessionID: req.SessionID,
			Events:    []protocol.TranscriptEvent{},
			HasMore:   false,
		}, nil
	}
	return d.agentMgr.ReadHistory(ctx, req)
}

func handleJSONRPC[Req any, Resp any](raw json.RawMessage, fn func(Req) (Resp, error)) protocol.RPCResponse {
	var req Req
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &req); err != nil {
			return protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
		}
	}
	res, err := fn(req)
	if err != nil {
		return protocol.RPCResponse{OK: false, Error: protocol.RedactText(err.Error())}
	}
	out, _ := json.Marshal(res)
	return protocol.RPCResponse{OK: true, Result: protocol.RedactJSON(out)}
}
