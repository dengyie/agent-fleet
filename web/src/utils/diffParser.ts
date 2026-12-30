import type { DiffFile, DiffLine } from "../components/ui/DiffViewer";

const EXT_LANG_MAP: Record<string, string> = {
  ts: "typescript",
  tsx: "tsx",
  js: "javascript",
  jsx: "jsx",
  go: "go",
  py: "python",
  rs: "rust",
  md: "markdown",
  json: "json",
  yaml: "yaml",
  yml: "yaml",
  css: "css",
  html: "html",
  sh: "bash",
  sql: "sql",
};

function detectLanguage(filename: string): string | undefined {
  const clean = filename.split("?")[0];
  const idx = clean.lastIndexOf(".");
  if (idx < 0 || idx === clean.length - 1) return undefined;
  return EXT_LANG_MAP[clean.slice(idx + 1).toLowerCase()];
}

function stripDiffPrefix(pathStr: string): string {
  const trimmed = pathStr.trim();
  if (trimmed.startsWith("a/") || trimmed.startsWith("b/")) {
    return trimmed.slice(2);
  }
  return trimmed;
}

function parseDiffGitFilename(rest: string): string {
  // Handle quoted or unquoted paths containing spaces by locating the ` b/` delimiter.
  const bMarker = rest.indexOf(" b/");
  if (bMarker >= 0) {
    return rest.slice(bMarker + 3).replace(/^"|"$/g, "").trim();
  }
  const parts = rest.split(" ");
  return stripDiffPrefix(parts[parts.length - 1] || parts[0] || "patch");
}

/**
 * Parses a standard unified git diff patch string into DiffFile[] for DiffViewer.
 */
export function parseUnifiedDiff(patch?: string): DiffFile[] {
  if (!patch || !patch.trim()) return [];

  const files: DiffFile[] = [];
  let current: DiffFile | null = null;
  let inHunk = false;
  let oldLine = 1;
  let newLine = 1;

  const pushCurrent = () => {
    if (current && (current.lines.length > 0 || current.filename)) {
      files.push(current);
    }
  };

  const normalized = patch.replace(/\r\n/g, "\n");
  const rawLines = normalized.split("\n");
  // Drop the single trailing empty element produced by a final newline so no phantom blank line is rendered.
  if (rawLines.length > 0 && rawLines[rawLines.length - 1] === "") {
    rawLines.pop();
  }
  for (const raw of rawLines) {
    if (raw.startsWith("diff --git ")) {
      pushCurrent();
      inHunk = false;
      oldLine = 1;
      newLine = 1;
      const filename = parseDiffGitFilename(raw.slice("diff --git ".length));
      current = { filename, language: detectLanguage(filename), lines: [] };
      continue;
    }

    if (raw.startsWith("--- ") && !inHunk) {
      const target = raw.slice(4).trim();
      if (!current) {
        const filename = target === "/dev/null" ? "new_file" : stripDiffPrefix(target);
        current = { filename, language: detectLanguage(filename), lines: [] };
      }
      continue;
    }

    if (raw.startsWith("+++ ") && !inHunk) {
      const target = raw.slice(4).trim();
      if (target !== "/dev/null") {
        const filename = stripDiffPrefix(target);
        if (!current) {
          current = { filename, language: detectLanguage(filename), lines: [] };
        } else {
          current.filename = filename;
          current.language = detectLanguage(filename);
        }
      }
      continue;
    }

    if (raw.startsWith("@@")) {
      inHunk = true;
      if (!current) {
        current = { filename: "patch", lines: [] };
      }
      const match = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
      if (match) {
        oldLine = Math.max(0, Number.parseInt(match[1], 10) || 1);
        newLine = Math.max(0, Number.parseInt(match[2], 10) || 1);
      } else {
        oldLine = 1;
        newLine = 1;
      }
      current.lines.push({ type: "context", content: raw, isHunkHeader: true });
      continue;
    }

    if (!inHunk) {
      // Skip git metadata headers like index, new file mode, etc.
      continue;
    }

    if (!current) {
      current = { filename: "patch", lines: [] };
    }

    if (raw.startsWith("\\ No newline at end of file")) {
      continue;
    }

    const prefix = raw[0];
    let line: DiffLine;
    if (prefix === "+") {
      line = { type: "add", content: raw.slice(1), newNo: newLine };
      newLine += 1;
    } else if (prefix === "-") {
      line = { type: "remove", content: raw.slice(1), oldNo: oldLine };
      oldLine += 1;
    } else if (prefix === " ") {
      line = { type: "context", content: raw.slice(1), oldNo: oldLine, newNo: newLine };
      oldLine += 1;
      newLine += 1;
    } else {
      line = { type: "context", content: raw, oldNo: oldLine, newNo: newLine };
      oldLine += 1;
      newLine += 1;
    }
    current.lines.push(line);
  }

  pushCurrent();
  return files;
}
