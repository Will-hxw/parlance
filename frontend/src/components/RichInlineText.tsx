import React from 'react';

interface RichInlineTextProps {
  text: string;
  onJumpTimeMs?: (ms: number) => void;
  className?: string;
}

export function parseTsToMs(ts: string): number {
  const m = (ts || '').match(/(?:(\d{1,2}):)?(\d{1,3}):(\d{2})/);
  if (!m) return 0;
  const h = Number(m[1] || 0);
  const mins = Number(m[2] || 0);
  const secs = Number(m[3] || 0);
  if ([h, mins, secs].some((n) => Number.isNaN(n))) return 0;
  return (h * 3600 + mins * 60 + secs) * 1000;
}

const TS_CHIP_RE = /^\[(?:\d{1,2}:)?\d{1,3}:\d{2}(?:\s*[–—\-~]\s*(?:\d{1,2}:)?\d{1,3}:\d{2})?\]$/;
const TOKEN_RE =
  /(\*\*[^*]+\*\*|`[^`]+`|\[(?:\d{1,2}:)?\d{1,3}:\d{2}(?:\s*[–—\-~]\s*(?:\d{1,2}:)?\d{1,3}:\d{2})?\])/g;

function renderInnerTokens(
  text: string,
  onJumpTimeMs?: (ms: number) => void,
  keyPrefix = ''
): React.ReactNode {
  const segments = text.split(TOKEN_RE);
  return segments.map((seg, idx) => {
    if (!seg) return null;
    const key = `${keyPrefix}${idx}`;
    if (seg.startsWith('**') && seg.endsWith('**') && seg.length > 4) {
      const inner = seg.slice(2, -2);
      return (
        <strong
          key={key}
          className="font-semibold"
          style={{ color: 'var(--hl-fg)' }}
        >
          {renderInnerTokens(inner, onJumpTimeMs, `${key}-b-`)}
        </strong>
      );
    }
    if (seg.startsWith('`') && seg.endsWith('`') && seg.length > 2) {
      return (
        <code
          key={key}
          className="font-mono-meta mx-[1px] rounded-[4px] px-1 py-[0.5px] text-[0.9em] font-medium"
          style={{ background: 'var(--code-chip-bg)', color: 'var(--code-chip-fg)' }}
        >
          {seg.slice(1, -1)}
        </code>
      );
    }
    if (TS_CHIP_RE.test(seg)) {
      const inner = seg.slice(1, -1);
      if (onJumpTimeMs) {
        return (
          <button
            key={key}
            type="button"
            onClick={() => onJumpTimeMs(parseTsToMs(inner))}
            title={`定位到左侧 ${inner} 附近发言`}
            className="tactile font-mono-meta mx-[2px] inline-flex items-center rounded-[5px] px-1.5 py-[0.5px] text-[0.86em] font-medium align-baseline"
            style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
          >
            {inner}
          </button>
        );
      }
      return (
        <span
          key={key}
          className="font-mono-meta mx-[2px] rounded-[5px] px-1 py-[0.5px] text-[0.86em]"
          style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
        >
          {inner}
        </span>
      );
    }
    return <React.Fragment key={key}>{seg}</React.Fragment>;
  });
}

/**
 * Lightweight, XSS-safe inline formatter for Memory & Advisor cards:
 * - **keyword** -> subtle tinted bold highlight (recursively supports **[MM:SS]**)
 * - `metric/term` -> crisp monospace pill
 * - [MM:SS] or [MM:SS–MM:SS] -> clickable timestamp chip jumping to the left transcript timeline
 */
export const RichInlineText: React.FC<RichInlineTextProps> = React.memo(
  ({ text, onJumpTimeMs, className = '' }) => {
    if (!text) return null;
    return <span className={className}>{renderInnerTokens(text, onJumpTimeMs)}</span>;
  }
);
RichInlineText.displayName = 'RichInlineText';
