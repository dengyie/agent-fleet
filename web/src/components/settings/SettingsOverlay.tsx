import React, { useEffect, useRef } from "react";
import { LiquidGlass } from "../ui/LiquidGlass";
import { UiIcon } from "../ui/UiIcon";

interface SettingsOverlayProps {
  children: React.ReactNode;
  onClose: () => void;
}

export const SettingsOverlay: React.FC<SettingsOverlayProps> = ({ children, onClose }) => {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const backdropStart = useRef<{ x: number; y: number } | null>(null);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    dialog.showModal();
    return () => {
      if (dialog.open) dialog.close();
    };
  }, []);

  const closeFromBackdrop = (event: React.MouseEvent<HTMLDialogElement>) => {
    const start = backdropStart.current;
    backdropStart.current = null;
    if (
      event.target === event.currentTarget && start &&
      Math.hypot(event.clientX - start.x, event.clientY - start.y) < 8
    ) onClose();
  };

  return (
    <dialog
      ref={dialogRef}
      aria-label="设置"
      className="settings-overlay fixed inset-0 m-0 h-full max-h-none w-full max-w-none overflow-hidden border-0 bg-transparent p-3 text-[var(--fleet-text)] backdrop:bg-[rgba(23,29,23,.36)] backdrop:backdrop-blur-sm sm:p-6"
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      onMouseDown={(event) => {
        backdropStart.current = event.target === event.currentTarget
          ? { x: event.clientX, y: event.clientY }
          : null;
      }}
      onMouseUp={closeFromBackdrop}
    >
      <div className="settings-overlay-enter mx-auto flex h-full w-full max-w-6xl items-center justify-center">
        <LiquidGlass
          variant="card"
          intensity="thick"
          interactive={false}
          className="relative flex h-full max-h-[min(900px,94vh)] w-full flex-col overflow-hidden !rounded-3xl !border-[var(--fleet-border)] !bg-[var(--fleet-panel)]/95 !p-0 shadow-[0_28px_100px_rgba(18,25,18,.28)] select-text"
        >
          <button
            type="button"
            aria-label="关闭设置"
            onClick={onClose}
            className="absolute right-4 top-4 z-20 grid h-9 w-9 place-items-center rounded-xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)]/80 text-[var(--fleet-muted)] shadow-sm transition hover:bg-[var(--fleet-hover)] hover:text-[var(--fleet-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--fleet-accent)]"
          >
            <UiIcon name="x" size={16} />
          </button>
          <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
        </LiquidGlass>
      </div>
    </dialog>
  );
};
