import React, { useEffect, useRef, useState } from "react";
import { ArrowDown } from "./UiIcon";

export interface AutoScrollAnchorProps {
  isStreaming?: boolean;
  contentKey?: number | string;
  className?: string;
}

function findScrollContainer(el: HTMLElement | null): HTMLElement | null {
  let node = el?.parentElement ?? null;
  while (node) {
    const style = window.getComputedStyle(node);
    const overflowY = style.overflowY;
    if ((overflowY === "auto" || overflowY === "scroll" || overflowY === "overlay") && node.scrollHeight >= node.clientHeight) {
      return node;
    }
    node = node.parentElement;
  }
  return null;
}

export const AutoScrollAnchor: React.FC<AutoScrollAnchorProps> = ({
  isStreaming = false,
  contentKey,
  className = "",
}) => {
  const bottomRef = useRef<HTMLDivElement>(null);
  const scrollContainerRef = useRef<HTMLElement | null>(null);
  const [isAtBottom, setIsAtBottom] = useState(true);

  useEffect(() => {
    const container = findScrollContainer(bottomRef.current);
    scrollContainerRef.current = container;

    const handleScroll = () => {
      if (container) {
        const distanceFromBottom = container.scrollHeight - (container.scrollTop + container.clientHeight);
        setIsAtBottom(distanceFromBottom < 80);
      } else {
        const windowHeight = window.innerHeight;
        const documentHeight = document.documentElement.scrollHeight;
        const scrollTop = window.scrollY || document.documentElement.scrollTop;
        const distanceFromBottom = documentHeight - (scrollTop + windowHeight);
        setIsAtBottom(distanceFromBottom < 80);
      }
    };

    const target: HTMLElement | Window = container ?? window;
    target.addEventListener("scroll", handleScroll, { passive: true });
    handleScroll();
    return () => target.removeEventListener("scroll", handleScroll);
  }, []);

  // Auto follow scroll during streaming or content updates only if user is already at bottom
  useEffect(() => {
    if (isAtBottom && (isStreaming || contentKey !== undefined)) {
      bottomRef.current?.scrollIntoView({ behavior: "auto" });
    }
  }, [isStreaming, contentKey, isAtBottom]);

  const scrollToBottom = () => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  };

  return (
    <>
      <div ref={bottomRef} className={`h-px w-full pointer-events-none ${className}`} />

      {/* Floating "Back to Bottom" Button */}
      {!isAtBottom && (
        <button
          type="button"
          onClick={scrollToBottom}
          className="fixed bottom-24 right-8 z-30 p-2.5 rounded-full bg-white dark:bg-zinc-800 text-zinc-600 dark:text-zinc-200 border border-zinc-200 dark:border-zinc-700 shadow-lg hover:shadow-xl hover:scale-105 active:scale-95 transition-all flex items-center gap-1.5 text-xs font-medium"
          title="Scroll to bottom"
        >
          <ArrowDown className="w-4 h-4" />
          {isStreaming && (
            <span className="w-2 h-2 rounded-full bg-blue-500 animate-ping" />
          )}
        </button>
      )}
    </>
  );
};
