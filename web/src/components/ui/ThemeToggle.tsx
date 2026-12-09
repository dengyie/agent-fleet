import React, { useEffect, useRef, useState } from "react";
import { Sun, Moon, Monitor, UiIcon } from "./UiIcon";

export type ThemeMode = "auto" | "light" | "dark";
type ResolvedTheme = "light" | "dark";

export interface ThemeToggleProps {
  storageKey?: string;
  onChange?: (mode: ThemeMode, resolved: ResolvedTheme) => void;
  className?: string;
  variant?: "segmented" | "menu";
}

const THEME_LABELS: Record<ThemeMode, string> = {
  light: "浅色",
  dark: "深色",
  auto: "自动 · 跟随系统",
};

const THEME_ICON = {
  light: Sun,
  dark: Moon,
  auto: Monitor,
} as const;

function readTheme(storageKey: string): ThemeMode {
  try {
    const stored = window.localStorage.getItem(storageKey);
    if (stored === "light" || stored === "dark" || stored === "auto") return stored;
  } catch {
    // The theme still works for this page when storage is unavailable.
  }
  return "auto";
}

function resolveTheme(mode: ThemeMode, prefersDark: boolean): ResolvedTheme {
  return mode === "auto" ? (prefersDark ? "dark" : "light") : mode;
}

function applyTheme(mode: ThemeMode, storageKey: string, persist: boolean): ResolvedTheme {
  const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
  const resolved = resolveTheme(mode, prefersDark);
  document.documentElement.dataset.theme = mode;
  document.documentElement.dataset.resolvedTheme = resolved;
  document.documentElement.style.colorScheme = resolved;
  document.documentElement.classList.toggle("dark", resolved === "dark");
  if (persist) {
    try {
      window.localStorage.setItem(storageKey, mode);
    } catch {
      // Keep the selected theme in memory when storage is unavailable.
    }
  }
  return resolved;
}

export const ThemeToggle: React.FC<ThemeToggleProps> = ({
  storageKey = "mango-theme",
  onChange,
  className = "",
  variant = "segmented",
}) => {
  const [mode, setMode] = useState<ThemeMode>(() => readTheme(storageKey));
  const [menuOpen, setMenuOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const itemRefs = useRef<Array<HTMLButtonElement | null>>([]);

  useEffect(() => {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const applyCurrent = () => {
      const resolved = applyTheme(mode, storageKey, false);
      onChange?.(mode, resolved);
    };
    const handleStorage = (event: StorageEvent) => {
      if (event.key !== storageKey) return;
      const next = event.newValue === "light" || event.newValue === "dark" ? event.newValue : "auto";
      setMode(next);
    };

    applyCurrent();
    media.addEventListener("change", applyCurrent);
    window.addEventListener("storage", handleStorage);
    return () => {
      media.removeEventListener("change", applyCurrent);
      window.removeEventListener("storage", handleStorage);
    };
  }, [mode, onChange, storageKey]);

  useEffect(() => {
    if (!menuOpen) return;
    const handlePointerDown = (event: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setMenuOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setMenuOpen(false);
        triggerRef.current?.focus();
      } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const focused = itemRefs.current.findIndex((item) => item === document.activeElement);
        if (focused < 0) {
          itemRefs.current[["light", "dark", "auto"].indexOf(mode)]?.focus();
          return;
        }
        const current = focused;
        const direction = event.key === "ArrowDown" ? 1 : -1;
        const next = (current + direction + itemRefs.current.length) % itemRefs.current.length;
        itemRefs.current[next]?.focus();
      }
    };
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [menuOpen, mode]);

  const chooseTheme = (next: ThemeMode) => {
    const resolved = applyTheme(next, storageKey, true);
    setMode(next);
    onChange?.(next, resolved);
    setMenuOpen(false);
    triggerRef.current?.focus();
  };

  if (variant === "menu") {
    const Icon = THEME_ICON[mode];
    return (
      <div ref={rootRef} className={`relative ${className}`}>
        <button
          ref={triggerRef}
          type="button"
          aria-label={`外观主题：${THEME_LABELS[mode]}`}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
          title={`外观主题：${THEME_LABELS[mode]}`}
          onClick={() => setMenuOpen((open) => !open)}
          className="grid h-9 w-9 place-items-center rounded-xl border border-zinc-200 bg-white/70 text-zinc-600 transition-colors hover:bg-white hover:text-zinc-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--fleet-accent)] dark:border-zinc-700 dark:bg-zinc-900/70 dark:text-zinc-300 dark:hover:bg-zinc-800 dark:hover:text-zinc-100"
        >
          <Icon className="h-4 w-4" />
        </button>
        {menuOpen && (
          <div
            role="menu"
            aria-label="外观主题"
            className="absolute right-0 top-[calc(100%+8px)] z-[80] w-52 rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] p-1.5 text-[var(--fleet-text)] shadow-[0_18px_55px_rgba(24,32,24,.2)] backdrop-blur-xl"
          >
            <p className="px-2.5 py-2 text-[11px] font-medium text-[var(--fleet-muted)]">外观主题</p>
            {(["light", "dark", "auto"] as const).map((option, index) => {
              const OptionIcon = THEME_ICON[option];
              return (
                <button
                  key={option}
                  ref={(el) => { itemRefs.current[index] = el; }}
                  type="button"
                  role="menuitemradio"
                  aria-checked={mode === option}
                  onClick={() => chooseTheme(option)}
                  className="flex min-h-10 w-full items-center gap-2.5 rounded-xl px-2.5 text-left text-xs transition-colors hover:bg-[var(--fleet-hover)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--fleet-accent)]"
                >
                  <OptionIcon className="h-4 w-4 text-[var(--fleet-muted)]" />
                  <span>{THEME_LABELS[option]}</span>
                  {mode === option && <UiIcon name="check" size={14} className="ml-auto text-[var(--fleet-link)]" />}
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  }

  return (
    <div
      className={`inline-flex items-center rounded-xl border border-zinc-200/80 bg-zinc-100 p-1 text-xs font-medium text-zinc-500 dark:border-zinc-700/80 dark:bg-zinc-800/80 dark:text-zinc-400 ${className}`}
      role="group"
      aria-label="外观主题"
    >
      {(["auto", "light", "dark"] as const).map((option) => {
        const Icon = THEME_ICON[option];
        return (
          <button
            key={option}
            type="button"
            aria-pressed={mode === option}
            onClick={() => chooseTheme(option)}
            title={THEME_LABELS[option]}
            className={`flex items-center gap-1.5 rounded-lg px-2.5 py-1 transition-colors ${
              mode === option
                ? "bg-white font-semibold text-zinc-900 shadow-sm dark:bg-zinc-900 dark:text-zinc-100"
                : "hover:text-zinc-900 dark:hover:text-zinc-100"
            }`}
          >
            <Icon className="h-3.5 w-3.5" />
            <span>{option === "auto" ? "自动" : option === "light" ? "浅色" : "深色"}</span>
          </button>
        );
      })}
    </div>
  );
};
