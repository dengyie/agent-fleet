// Checked awesome-ui v3.19.0 registry (no xterm terminal emulator); using MIT @xterm/xterm in lazy Vite chunk with UiIcon/Tag/StatusIndicator
import React, { useCallback, useEffect, useRef, useState } from "react";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { api, ApiError } from "../../api/client";
import { subscribeTerminalEvents } from "../../api/sse";
import type { TerminalOpenResponse } from "../../api/types";
import { StatusIndicator, type StatusType } from "../ui/StatusIndicator";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface SessionTerminalPaneProps {
  sessionId: string;
  onClose: () => void;
}

function decodeBase64ToBytes(b64: string): Uint8Array {
  if (!b64) return new Uint8Array(0);
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

function encodeBytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

const maxTerminalChunkBytes = 12 * 1024;
const terminalHeightStorageKey = "agf.terminalHeight";
const minTerminalHeight = 160;
const maxTerminalHeight = 600;
const defaultTerminalHeight = 224;

function loadStoredTerminalHeight(): number {
  if (typeof window === "undefined") return defaultTerminalHeight;
  try {
    const raw = window.localStorage.getItem(terminalHeightStorageKey);
    const parsed = raw ? Number.parseInt(raw, 10) : NaN;
    if (Number.isFinite(parsed)) {
      return Math.min(maxTerminalHeight, Math.max(minTerminalHeight, parsed));
    }
  } catch {
    // Ignore storage errors
  }
  return defaultTerminalHeight;
}

export const SessionTerminalPane: React.FC<SessionTerminalPaneProps> = ({
  sessionId,
  onClose,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const terminalRef = useRef<Terminal | null>(null);
  const fitAddonRef = useRef<FitAddon | null>(null);
  const activeIdRef = useRef<string | null>(null);
  const lastSeqRef = useRef<number>(0);
  const initDimsRef = useRef<{ cols: number; rows: number }>({ cols: 100, rows: 24 });
  const inputChainRef = useRef<Promise<void>>(Promise.resolve());
  const utf8DecoderRef = useRef<TextDecoder | null>(null);

  const [terminals, setTerminals] = useState<TerminalOpenResponse[]>([]);
  const terminalsRef = useRef<TerminalOpenResponse[]>([]);
  const [exitedMap, setExitedMap] = useState<Record<string, string>>({});
  const exitedMapRef = useRef<Record<string, string>>({});
  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  const resizeCleanupRef = useRef<(() => void) | null>(null);
  const [creatingTerminal, setCreatingTerminal] = useState(false);
  const [meta, setMeta] = useState<TerminalOpenResponse | null>(null);
  const [connState, setConnState] = useState<
    "connecting" | "running" | "exited" | "error"
  >("connecting");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [exitNotice, setExitNotice] = useState<string | null>(null);
  const [xtermFallback, setXtermFallback] = useState(false);
  const [fallbackLog, setFallbackLog] = useState("");
  const [fallbackInput, setFallbackInput] = useState("");
  const [closing, setClosing] = useState(false);
  const [heightPx, setHeightPx] = useState<number>(loadStoredTerminalHeight);
  const [maximized, setMaximized] = useState(false);
  const dragStartRef = useRef<{ y: number; h: number } | null>(null);

  useEffect(() => {
    terminalsRef.current = terminals;
  }, [terminals]);

  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      resizeCleanupRef.current?.();
      resizeCleanupRef.current = null;
    };
  }, []);

  const markTerminalExited = useCallback((tid: string, message: string) => {
    exitedMapRef.current = { ...exitedMapRef.current, [tid]: message };
    setExitedMap((prev) => (prev[tid] === message ? prev : { ...prev, [tid]: message }));
  }, []);

  const handleResizePointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    setMaximized(false);
    resizeCleanupRef.current?.();
    dragStartRef.current = { y: e.clientY, h: heightPx };
    const onMove = (ev: PointerEvent) => {
      if (!dragStartRef.current) return;
      const next = Math.min(
        maxTerminalHeight,
        Math.max(minTerminalHeight, dragStartRef.current.h + (ev.clientY - dragStartRef.current.y))
      );
      setHeightPx(next);
    };
    const cleanup = () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onCancel);
      if (resizeCleanupRef.current === cleanup) {
        resizeCleanupRef.current = null;
      }
    };
    const onUp = (ev: PointerEvent) => {
      cleanup();
      if (!dragStartRef.current) return;
      const finalH = Math.min(
        maxTerminalHeight,
        Math.max(minTerminalHeight, dragStartRef.current.h + (ev.clientY - dragStartRef.current.y))
      );
      dragStartRef.current = null;
      setHeightPx(finalH);
      try {
        window.localStorage.setItem(terminalHeightStorageKey, String(finalH));
      } catch {
        // Ignore storage errors
      }
    };
    const onCancel = () => {
      cleanup();
      dragStartRef.current = null;
    };
    resizeCleanupRef.current = cleanup;
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onCancel);
  };

  const appendBytes = useCallback((bytes: Uint8Array) => {
    if (bytes.length === 0) return;
    const term = terminalRef.current;
    if (term) {
      term.write(bytes);
    } else {
      if (!utf8DecoderRef.current) {
        utf8DecoderRef.current = new TextDecoder("utf-8");
      }
      const text = utf8DecoderRef.current.decode(bytes, { stream: true });
      setFallbackLog((prev) => (prev + text).slice(-32_000));
    }
  }, []);

  const sendInputChunk = useCallback((text: string) => {
    const tid = activeIdRef.current;
    if (!tid || !text) return;
    const rawBytes = new TextEncoder().encode(text);
    for (let offset = 0; offset < rawBytes.length; offset += maxTerminalChunkBytes) {
      const slice = rawBytes.subarray(offset, offset + maxTerminalChunkBytes);
      const data_b64 = encodeBytesToBase64(slice);
      inputChainRef.current = inputChainRef.current
        .then(() => api.sendTerminalInput(tid, { data_b64 }))
        .then(() => undefined)
        .catch((err) => {
          setErrorMsg(err instanceof Error ? err.message : "终端输入发送失败");
        });
    }
  }, []);

  const refreshSnapshot = useCallback(
    async (tid: string, forceReset = false) => {
      try {
        const snap = await api.getTerminalSnapshot(tid);
        if (activeIdRef.current !== tid) return;
        if (snap.data_b64 && (forceReset || snap.seq >= lastSeqRef.current)) {
          lastSeqRef.current = forceReset ? snap.seq : Math.max(lastSeqRef.current, snap.seq);
          if (terminalRef.current) {
            terminalRef.current.reset();
          } else {
            setFallbackLog("");
          }
          appendBytes(decodeBase64ToBytes(snap.data_b64));
        } else if (snap.seq > lastSeqRef.current) {
          lastSeqRef.current = snap.seq;
        }
        if (!snap.running) {
          const msg =
            typeof snap.exit_code === "number"
              ? `进程已退出 (exit_code=${snap.exit_code})`
              : "终端会话已退出";
          markTerminalExited(tid, msg);
          setConnState("exited");
          setExitNotice(msg);
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) {
          const msg = "终端会话已退出或不存在";
          markTerminalExited(tid, msg);
          if (activeIdRef.current === tid) {
            setConnState("exited");
            setExitNotice(msg);
          }
        }
      }
    },
    [appendBytes, markTerminalExited]
  );

  // Initialize xterm instance + open backend PTY session
  useEffect(() => {
    let cancelled = false;
    activeIdRef.current = null;
    lastSeqRef.current = 0;
    setTerminals([]);
    terminalsRef.current = [];
    exitedMapRef.current = {};
    setExitedMap({});
    setMeta(null);
    setConnState("connecting");
    setErrorMsg(null);
    setExitNotice(null);
    setFallbackLog("");

    let term: Terminal | null = null;
    let fitAddon: FitAddon | null = null;
    let resizeObserver: ResizeObserver | null = null;
    let resizeTimer: ReturnType<typeof setTimeout> | null = null;
    let lastCols = 0;
    let lastRows = 0;

    if (containerRef.current) {
      try {
        term = new Terminal({
          convertEol: false,
          cursorBlink: true,
          fontSize: 12,
          lineHeight: 1.25,
          fontFamily:
            'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace',
          theme: {
            background: "#09090b",
            foreground: "#e4e4e7",
            cursor: "#818cf8",
          },
        });
        fitAddon = new FitAddon();
        term.loadAddon(fitAddon);
        term.open(containerRef.current);
        fitAddon.fit();
        lastCols = term.cols;
        lastRows = term.rows;
        terminalRef.current = term;
        fitAddonRef.current = fitAddon;
        setXtermFallback(false);

        term.onData((data) => {
          sendInputChunk(data);
        });
      } catch {
        term = null;
        fitAddon = null;
        terminalRef.current = null;
        fitAddonRef.current = null;
        setXtermFallback(true);
      }
    }

    const scheduleResize = () => {
      const tid = activeIdRef.current;
      const curTerm = terminalRef.current;
      const curFit = fitAddonRef.current;
      if (!curTerm || !curFit) return;
      try {
        curFit.fit();
      } catch {
        return;
      }
      if (!tid || (curTerm.cols === lastCols && curTerm.rows === lastRows)) {
        return;
      }
      lastCols = curTerm.cols;
      lastRows = curTerm.rows;
      initDimsRef.current = { cols: lastCols, rows: lastRows };
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        void api.resizeTerminal(tid, lastCols, lastRows).catch(() => {
          // Ignore transient resize errors
        });
      }, 150);
    };

    if (containerRef.current && typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(() => {
        scheduleResize();
      });
      resizeObserver.observe(containerRef.current);
    }

    const initCols = term?.cols || 100;
    const initRows = term?.rows || 24;
    initDimsRef.current = { cols: initCols, rows: initRows };

    // Subscribe before opening/reattaching so early output and exit frames are never dropped.
    const unsubEvents = subscribeTerminalEvents((ev) => {
      const eventTid = ev.event.terminal_id;
      const tid = activeIdRef.current;
      if (ev.type === "exit") {
        const known =
          (tid && eventTid === tid) ||
          terminalsRef.current.some((t) => t.terminal_id === eventTid);
        if (!known) return;
        const reasonPart = ev.event.reason ? ` (${ev.event.reason})` : "";
        const msg = `终端会话已退出: code=${ev.event.exit_code}${reasonPart}`;
        markTerminalExited(eventTid, msg);
        if (tid && eventTid === tid) {
          setConnState("exited");
          setExitNotice(msg);
          appendBytes(new TextEncoder().encode(`\r\n[${msg}]\r\n`));
        }
        return;
      }
      if (!tid || eventTid !== tid) return;
      if (ev.event.seq > 0 && ev.event.seq <= lastSeqRef.current) {
        return;
      }
      if (ev.event.seq > lastSeqRef.current) {
        lastSeqRef.current = ev.event.seq;
      }
      try {
        appendBytes(decodeBase64ToBytes(ev.event.data_b64));
      } catch {
        // Ignore malformed base64 frames
      }
    });

    const attachOrOpen = async () => {
      try {
        const listed = await api.listSessionTerminals(sessionId);
        const list = listed.terminals ?? [];
        const existing = list[0];
        if (existing && existing.terminal_id) {
          if (cancelled) return;
          terminalsRef.current = list;
          setTerminals(list);
          activeIdRef.current = existing.terminal_id;
          setMeta(existing);
          setConnState("running");
          terminalRef.current?.focus();
          await refreshSnapshot(existing.terminal_id, true);
          return;
        }
      } catch {
        // Fall back to opening a new terminal if listing fails.
      }
      const opened = await api.openSessionTerminal(sessionId, {
        cols: initCols,
        rows: initRows,
      });
      if (cancelled) {
        return;
      }
      const nextOpened = [opened];
      terminalsRef.current = nextOpened;
      setTerminals(nextOpened);
      activeIdRef.current = opened.terminal_id;
      setMeta(opened);
      setConnState("running");
      terminalRef.current?.focus();
      void refreshSnapshot(opened.terminal_id, true);
    };

    void attachOrOpen().catch((err) => {
      if (cancelled) return;
      setConnState("error");
      setErrorMsg(
        err instanceof Error ? err.message : "启动交互终端失败"
      );
    });

    return () => {
      cancelled = true;
      unsubEvents();
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeObserver?.disconnect();
      if (term) {
        try {
          term.dispose();
        } catch {
          // Ignore dispose errors
        }
      }
      terminalRef.current = null;
      fitAddonRef.current = null;
      // Detach cleanly without destroying the remote PTY so toggling the drawer or
      // switching sessions preserves running shell processes.
      activeIdRef.current = null;
    };
  }, [sessionId, appendBytes, refreshSnapshot, sendInputChunk]);

  const activateTerminal = useCallback(
    (target: TerminalOpenResponse) => {
      activeIdRef.current = target.terminal_id;
      lastSeqRef.current = 0;
      setMeta(target);
      const exitedMsg = exitedMapRef.current[target.terminal_id];
      setConnState(exitedMsg ? "exited" : "running");
      setExitNotice(exitedMsg ?? null);
      setErrorMsg(null);
      if (terminalRef.current) {
        terminalRef.current.reset();
        terminalRef.current.focus();
      } else {
        setFallbackLog("");
      }
      if (!exitedMsg) {
        const dims = initDimsRef.current;
        if (target.cols !== dims.cols || target.rows !== dims.rows) {
          void api.resizeTerminal(target.terminal_id, dims.cols, dims.rows).catch(() => {
            // Ignore transient resize errors
          });
        }
      }
      void refreshSnapshot(target.terminal_id, true);
    },
    [refreshSnapshot]
  );

  const handleNewTerminal = async () => {
    if (creatingTerminal || closing) return;
    const reqSessionId = sessionId;
    setCreatingTerminal(true);
    setErrorMsg(null);
    try {
      const opened = await api.openSessionTerminal(reqSessionId, initDimsRef.current);
      if (!mountedRef.current || sessionIdRef.current !== reqSessionId) return;
      const nextList = terminalsRef.current.some((t) => t.terminal_id === opened.terminal_id)
        ? terminalsRef.current
        : [...terminalsRef.current, opened];
      terminalsRef.current = nextList;
      setTerminals(nextList);
      activateTerminal(opened);
    } catch (err) {
      if (!mountedRef.current || sessionIdRef.current !== reqSessionId) return;
      setErrorMsg(err instanceof Error ? err.message : "新建交互终端失败");
    } finally {
      if (mountedRef.current && sessionIdRef.current === reqSessionId) {
        setCreatingTerminal(false);
      }
    }
  };

  const handleCloseClick = async () => {
    if (closing) return;
    const reqSessionId = sessionId;
    const tid = activeIdRef.current;
    setClosing(true);
    activeIdRef.current = null;
    if (tid) {
      try {
        await api.closeTerminal(tid);
      } catch {
        // Best-effort close
      }
    }
    if (!mountedRef.current || sessionIdRef.current !== reqSessionId) return;
    const remaining = terminalsRef.current.filter((t) => t.terminal_id !== tid);
    terminalsRef.current = remaining;
    setTerminals(remaining);
    const nextTab = remaining[0] ?? null;
    if (tid && exitedMapRef.current[tid]) {
      const nextExited = { ...exitedMapRef.current };
      delete nextExited[tid];
      exitedMapRef.current = nextExited;
      setExitedMap(nextExited);
    }
    setClosing(false);
    if (nextTab) {
      activateTerminal(nextTab);
      return;
    }
    onClose();
  };

  const indicatorStatus: StatusType =
    connState === "running"
      ? "online"
      : connState === "connecting"
        ? "connecting"
        : connState === "error"
          ? "error"
          : "offline";

  const statusLabel =
    connState === "running"
      ? "已连接"
      : connState === "connecting"
        ? "连接中"
        : connState === "error"
          ? "错误"
          : "已退出";

  return (
    <section
      aria-label="交互式终端"
      className="flex flex-col border-b border-zinc-200 dark:border-zinc-800 bg-zinc-950 text-zinc-100 shrink-0"
    >
      {/* Terminal Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-800 bg-zinc-900 px-3 py-1.5 text-xs">
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <UiIcon name="terminal" size={13} className="text-indigo-400 shrink-0" />
          <span className="font-semibold text-zinc-100">交互终端</span>
          <StatusIndicator status={indicatorStatus} label={statusLabel} />
          {terminals.length > 0 && (
            <div
              role="tablist"
              aria-label="终端标签页"
              className="flex items-center gap-1"
            >
              {terminals.map((t, idx) => {
                const selected = t.terminal_id === meta?.terminal_id;
                const tabExited = Boolean(exitedMap[t.terminal_id]);
                return (
                  <button
                    key={t.terminal_id}
                    type="button"
                    role="tab"
                    disabled={closing}
                    aria-selected={selected}
                    title={tabExited ? `${t.shell || t.terminal_id} (已退出)` : (t.shell || t.terminal_id)}
                    onClick={() => activateTerminal(t)}
                    className={`rounded-md border px-2 py-0.5 text-[10.5px] font-medium transition-colors disabled:opacity-50 ${
                      selected
                        ? "border-indigo-500/80 bg-indigo-950/70 text-indigo-200"
                        : "border-zinc-700 bg-zinc-800/80 text-zinc-400 hover:bg-zinc-700 hover:text-zinc-200"
                    }`}
                  >
                    终端 {idx + 1}{tabExited ? " · 已退出" : ""}
                  </button>
                );
              })}
            </div>
          )}
          <button
            type="button"
            disabled={creatingTerminal || closing}
            onClick={() => void handleNewTerminal()}
            aria-label="新建终端"
            title="在当前会话打开新的交互终端"
            className="inline-flex items-center gap-1 rounded-md border border-zinc-700 bg-zinc-800 px-1.5 py-0.5 text-[10.5px] text-zinc-300 hover:bg-zinc-700 disabled:opacity-50"
          >
            <UiIcon
              name={creatingTerminal ? "loader" : "plus"}
              size={11}
              className={creatingTerminal ? "animate-spin" : undefined}
            />
            <span>新建</span>
          </button>
          {meta?.shell && <Tag size="sm" tone="sky" label={meta.shell} />}
          {meta?.pty_mode && (
            <Tag size="sm" tone="indigo" label={meta.pty_mode} />
          )}
          {meta?.cwd_label && (
            <span className="font-mono text-[10.5px] text-zinc-400 truncate max-w-[200px]">
              {meta.cwd_label}
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {meta?.terminal_id && (
            <button
              type="button"
              onClick={() => void refreshSnapshot(meta.terminal_id, true)}
              title="重新拉取终端缓冲区快照"
              className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-800 px-2 py-1 text-[10.5px] text-zinc-300 hover:bg-zinc-700"
            >
              <UiIcon name="refresh" size={11} />
              <span>快照</span>
            </button>
          )}
          <button
            type="button"
            onClick={() => setMaximized((v) => !v)}
            title={maximized ? "还原终端高度" : "展开终端高度"}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-800 px-2 py-1 text-[10.5px] text-zinc-300 hover:bg-zinc-700"
          >
            <UiIcon name={maximized ? "chevron-up" : "chevron-down"} size={11} />
            <span>{maximized ? "还原" : "展开"}</span>
          </button>
          <button
            type="button"
            onClick={onClose}
            title="收起终端（保留后台会话）"
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-700 bg-zinc-800 px-2 py-1 text-[10.5px] text-zinc-300 hover:bg-zinc-700"
          >
            <span>收起</span>
          </button>
          <button
            type="button"
            disabled={closing}
            onClick={() => void handleCloseClick()}
            aria-label="关闭终端"
            className="inline-flex items-center gap-1 rounded-lg border border-rose-800/70 bg-rose-950/50 px-2 py-1 text-[10.5px] font-medium text-rose-300 hover:bg-rose-900/60 disabled:opacity-50"
          >
            <UiIcon name="x" size={11} />
            <span>关闭终端</span>
          </button>
        </div>
      </div>

      {errorMsg && (
        <div
          role="alert"
          className="flex items-center gap-2 border-b border-rose-900/60 bg-rose-950/40 px-3 py-1.5 text-[11px] text-rose-300"
        >
          <UiIcon name="alert-triangle" size={12} className="shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {exitNotice && (
        <div
          role="status"
          className="flex items-center gap-2 border-b border-amber-900/50 bg-amber-950/30 px-3 py-1 text-[11px] text-amber-300"
        >
          <UiIcon name="info" size={12} className="shrink-0" />
          <span>{exitNotice}</span>
        </div>
      )}

      {/* Terminal Viewport */}
      {xtermFallback ? (
        <div
          className={`flex flex-col bg-zinc-950 ${maximized ? "h-[55vh]" : ""}`}
          style={maximized ? undefined : { height: `${heightPx}px` }}
        >
          <pre
            data-testid="terminal-fallback-log"
            className="flex-1 overflow-auto p-3 font-mono text-xs text-zinc-200 whitespace-pre-wrap"
          >
            {fallbackLog || "等待终端输出..."}
          </pre>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              if (!fallbackInput) return;
              sendInputChunk(`${fallbackInput}\n`);
              setFallbackInput("");
            }}
            className="flex items-center gap-2 border-t border-zinc-800 px-3 py-1.5"
          >
            <input
              type="text"
              value={fallbackInput}
              onChange={(e) => setFallbackInput(e.target.value)}
              placeholder="输入命令并回车发送..."
              className="flex-1 bg-transparent font-mono text-xs text-zinc-100 focus:outline-none"
            />
            <button
              type="submit"
              className="rounded bg-indigo-600 px-2.5 py-1 text-[11px] font-medium text-white"
            >
              发送
            </button>
          </form>
        </div>
      ) : (
        <div
          ref={containerRef}
          data-testid="session-terminal-container"
          aria-label="交互终端画布"
          onClick={() => terminalRef.current?.focus()}
          className={`w-full overflow-hidden bg-zinc-950 px-2 py-1 ${maximized ? "h-[55vh]" : ""}`}
          style={maximized ? undefined : { height: `${heightPx}px` }}
        />
      )}
      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label="调整终端高度"
        onPointerDown={handleResizePointerDown}
        className="h-1.5 w-full cursor-row-resize bg-zinc-900 hover:bg-indigo-500/40 transition-colors flex items-center justify-center"
      >
        <span className="h-0.5 w-10 rounded-full bg-zinc-700" />
      </div>
    </section>
  );
};

export default SessionTerminalPane;
