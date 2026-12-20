/**
 * Pure parser and lightweight SQL tokenizer for Git-style unified ERP SQL diffs.
 *
 * Matches the canonical format emitted by
 * `src/control_tower/graph/nodes/dry_run_diff.py` over:
 * - `erp.shipments`
 * - `erp.allocations`
 * - `erp.inventory`
 */

export type DiffLineKind = "hunk" | "add" | "del" | "ctx";

export type SqlTokenKind =
  | "keyword"
  | "table"
  | "string"
  | "number"
  | "punctuation"
  | "plain";

export interface SqlToken {
  kind: SqlTokenKind;
  value: string;
}

export interface ParsedDiffLine {
  kind: DiffLineKind;
  oldLine: number | null;
  newLine: number | null;
  /** Line content without the leading `+` / `-` / ` ` diff sigil. */
  text: string;
  /** Raw diff line including sigil. */
  raw: string;
  tokens: SqlToken[];
}

export interface ParsedDiffSection {
  table: string;
  header: string;
  fromFile: string | null;
  toFile: string | null;
  addedCount: number;
  removedCount: number;
  lines: ParsedDiffLine[];
}

export interface ParsedSqlDiff {
  sections: ParsedDiffSection[];
  totalAdded: number;
  totalRemoved: number;
  tables: string[];
}

const SQL_KEYWORDS = new Set([
  "INSERT",
  "INTO",
  "VALUES",
  "UPDATE",
  "SET",
  "DELETE",
  "FROM",
  "WHERE",
  "AND",
  "OR",
  "NULL",
  "TRUE",
  "FALSE",
]);

const HUNK_RE = /^@@\s+-(\d+)(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@/;
const GIT_HEADER_RE = /^diff --git a\/(\S+) b\/(\S+)$/;
const SHA256_RE = /^[0-9a-f]{64}$/i;

export function isSha256Hex(value: string | null | undefined): value is string {
  return typeof value === "string" && SHA256_RE.test(value);
}

export function formatShortHash(
  hash: string | null | undefined,
  visibleChars = 12,
): string {
  if (!hash) {
    return "—";
  }
  if (hash.length <= visibleChars + 6) {
    return hash;
  }
  return `${hash.slice(0, visibleChars)}…${hash.slice(-6)}`;
}

/**
 * Deterministic SQL syntax tokenizer handling escaped single quotes (`''`),
 * `erp.*` table identifiers, numeric literals and uppercase SQL keywords.
 */
export function tokenizeSqlLine(text: string): SqlToken[] {
  const tokens: SqlToken[] = [];
  let i = 0;

  while (i < text.length) {
    const ch = text[i]!;

    // Single-quoted SQL literal (supports doubled '' escapes)
    if (ch === "'") {
      let j = i + 1;
      while (j < text.length) {
        if (text[j] === "'") {
          if (text[j + 1] === "'") {
            j += 2;
            continue;
          }
          j += 1;
          break;
        }
        j += 1;
      }
      tokens.push({ kind: "string", value: text.slice(i, j) });
      i = j;
      continue;
    }

    // Whitespace run
    if (/\s/.test(ch)) {
      let j = i + 1;
      while (j < text.length && /\s/.test(text[j]!)) {
        j += 1;
      }
      tokens.push({ kind: "plain", value: text.slice(i, j) });
      i = j;
      continue;
    }

    // Punctuation
    if ("(),;=*".includes(ch)) {
      tokens.push({ kind: "punctuation", value: ch });
      i += 1;
      continue;
    }

    // Identifiers (including schema-qualified erp.shipments) and keywords
    if (/[A-Za-z_]/.test(ch)) {
      let j = i + 1;
      while (j < text.length && /[A-Za-z0-9_.]/.test(text[j]!)) {
        j += 1;
      }
      const word = text.slice(i, j);
      if (word.startsWith("erp.")) {
        tokens.push({ kind: "table", value: word });
      } else if (SQL_KEYWORDS.has(word.toUpperCase())) {
        tokens.push({ kind: "keyword", value: word });
      } else {
        tokens.push({ kind: "plain", value: word });
      }
      i = j;
      continue;
    }

    // Numeric literals (integers and decimals)
    if (/[0-9]/.test(ch)) {
      let j = i + 1;
      while (j < text.length && /[0-9.]/.test(text[j]!)) {
        j += 1;
      }
      tokens.push({ kind: "number", value: text.slice(i, j) });
      i = j;
      continue;
    }

    // Fallback single character
    tokens.push({ kind: "plain", value: ch });
    i += 1;
  }

  return tokens;
}

/**
 * Parse a canonical unified Git SQL diff into per-table sections with line
 * numbers and syntax tokens. Safe on empty, partial, or non-git unified diffs.
 */
export function parseUnifiedSqlDiff(rawDiff: string | null | undefined): ParsedSqlDiff {
  if (!rawDiff || !rawDiff.trim()) {
    return { sections: [], totalAdded: 0, totalRemoved: 0, tables: [] };
  }

  const lines = rawDiff.replace(/\r\n/g, "\n").split("\n");
  const sections: ParsedDiffSection[] = [];
  let current: ParsedDiffSection | null = null;
  let oldLine = 0;
  let newLine = 0;
  let totalAdded = 0;
  let totalRemoved = 0;

  const ensureSection = (table: string, header: string): ParsedDiffSection => {
    const section: ParsedDiffSection = {
      table,
      header,
      fromFile: null,
      toFile: null,
      addedCount: 0,
      removedCount: 0,
      lines: [],
    };
    sections.push(section);
    return section;
  };

  for (const raw of lines) {
    if (!raw && sections.length === 0) {
      continue;
    }

    const gitMatch = GIT_HEADER_RE.exec(raw);
    if (gitMatch) {
      current = ensureSection(gitMatch[2] ?? gitMatch[1] ?? "erp.unknown", raw);
      oldLine = 0;
      newLine = 0;
      continue;
    }

    if (!current) {
      if (!raw.trim()) {
        continue;
      }
      if (raw.startsWith("--- ")) {
        const inferred = raw.slice(4).trim().replace(/^a\//, "");
        current = ensureSection(inferred || "erp.unknown", `diff --git a/${inferred} b/${inferred}`);
      } else {
        current = ensureSection("erp.unknown", "diff --git");
      }
    }

    if (raw.startsWith("--- ")) {
      current.fromFile = raw.slice(4).trim();
      continue;
    }
    if (raw.startsWith("+++ ")) {
      current.toFile = raw.slice(4).trim();
      continue;
    }

    const hunkMatch = HUNK_RE.exec(raw);
    if (hunkMatch) {
      oldLine = Number.parseInt(hunkMatch[1] ?? "1", 10);
      newLine = Number.parseInt(hunkMatch[2] ?? "1", 10);
      current.lines.push({
        kind: "hunk",
        oldLine: null,
        newLine: null,
        text: raw,
        raw,
        tokens: [],
      });
      continue;
    }

    if (raw.startsWith("+")) {
      const content = raw.slice(1);
      const assignedLine = newLine > 0 ? newLine : current.addedCount + 1;
      newLine = assignedLine + 1;
      current.addedCount += 1;
      totalAdded += 1;
      current.lines.push({
        kind: "add",
        oldLine: null,
        newLine: assignedLine,
        text: content,
        raw,
        tokens: tokenizeSqlLine(content),
      });
      continue;
    }

    if (raw.startsWith("-")) {
      const content = raw.slice(1);
      const assignedLine = oldLine > 0 ? oldLine : current.removedCount + 1;
      oldLine = assignedLine + 1;
      current.removedCount += 1;
      totalRemoved += 1;
      current.lines.push({
        kind: "del",
        oldLine: assignedLine,
        newLine: null,
        text: content,
        raw,
        tokens: tokenizeSqlLine(content),
      });
      continue;
    }

    if (raw.startsWith(" ")) {
      const content = raw.slice(1);
      const assignedOld = oldLine > 0 ? oldLine : null;
      const assignedNew = newLine > 0 ? newLine : null;
      if (oldLine > 0) {
        oldLine += 1;
      }
      if (newLine > 0) {
        newLine += 1;
      }
      current.lines.push({
        kind: "ctx",
        oldLine: assignedOld,
        newLine: assignedNew,
        text: content,
        raw,
        tokens: tokenizeSqlLine(content),
      });
    }
  }

  return {
    sections,
    totalAdded,
    totalRemoved,
    tables: sections.map((section) => section.table),
  };
}
