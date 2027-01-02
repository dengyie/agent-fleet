import React, { useEffect, useMemo, useRef } from "react";
import DOMPurify from "dompurify";
import { marked } from "marked";
import Prism from "../../utils/prismLanguages";
import { copyToClipboard } from "../../utils/clipboard";

const escapeAttribute = (value: string): string =>
  String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/"/g, "&quot;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");

const sanitizeMarkdownHtml = (rawHtml: string): string =>
  DOMPurify.sanitize(String(rawHtml), {
    USE_PROFILES: { html: true },
    FORBID_TAGS: ["style", "iframe", "object", "embed", "form"],
    FORBID_ATTR: ["style"],
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:|#|\/)/i,
  });

const markdownRenderer = new marked.Renderer();
markdownRenderer.code = function ({ text, lang }: { text: string; lang?: string }) {
  const normalizedLang = lang ? lang.toLowerCase().trim() : "";
  const language =
    normalizedLang && Prism.languages[normalizedLang] ? normalizedLang : null;
  let highlighted = escapeAttribute(text);
  if (language) {
    try {
      highlighted = Prism.highlight(text, Prism.languages[language], language);
    } catch {
      highlighted = escapeAttribute(text);
    }
  }

  return `
    <div class="relative group my-4 rounded-xl overflow-hidden border border-zinc-200 dark:border-zinc-800 bg-zinc-950">
      <div class="flex items-center justify-between px-4 py-1.5 bg-zinc-900/80 border-b border-zinc-800 text-xs text-zinc-400 font-mono">
        <span>${escapeAttribute(lang || "code")}</span>
        <button
          type="button"
          data-code="${encodeURIComponent(text)}"
          class="copy-btn hover:text-zinc-100 flex items-center gap-1 transition-colors"
        >
          Copy
        </button>
      </div>
      <pre class="p-4 overflow-x-auto text-sm text-zinc-100 font-mono leading-normal m-0 bg-transparent"><code>${highlighted}</code></pre>
    </div>
  `;
};

export interface StreamMarkdownProps {
  content: string;
  isStreaming?: boolean;
  className?: string;
}

export const StreamMarkdown: React.FC<StreamMarkdownProps> = React.memo(({
  content,
  isStreaming = false,
  className = "",
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const copyTimersRef = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());

  useEffect(() => {
    const timers = copyTimersRef.current;
    return () => {
      for (const timer of timers) clearTimeout(timer);
      timers.clear();
    };
  }, []);

  const htmlContent = useMemo(
    () =>
      sanitizeMarkdownHtml(
        marked.parse(content || "", {
          renderer: markdownRenderer,
          breaks: true,
          gfm: true,
        }) as string
      ),
    [content]
  );

  // Delegated safe copy handler (CSP safe, avoids inline onclick)
  const handleContainerClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const target = (e.target as HTMLElement).closest(".copy-btn");
    if (!target) return;
    const rawCode = target.getAttribute("data-code");
    if (rawCode) {
      void copyToClipboard(decodeURIComponent(rawCode)).then((ok) => {
        if (!ok) return;
        target.textContent = "Copied";
        const timer = setTimeout(() => {
          copyTimersRef.current.delete(timer);
          target.textContent = "Copy";
        }, 2000);
        copyTimersRef.current.add(timer);
      });
    }
  };

  return (
    <div
      ref={containerRef}
      onClick={handleContainerClick}
      className={`prose prose-zinc dark:prose-invert max-w-none text-sm leading-relaxed ${className}`}
    >
      <div
        dangerouslySetInnerHTML={{ __html: htmlContent }}
        className="inline-block w-full"
      />
      {isStreaming && (
        <span className="inline-block w-2 h-4 ml-1 -mb-0.5 bg-zinc-900 dark:bg-zinc-100 animate-pulse rounded-sm" />
      )}
    </div>
  );
});

StreamMarkdown.displayName = "StreamMarkdown";
