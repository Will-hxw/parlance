import React from 'react';

interface RichInlineTextProps {
  text: string;
  onJumpTimeMs?: (ms: number) => void;
  className?: string;
}

function parseTsToMs(ts: string): number {
  const parts = ts.split(':').map((x) => Number(x));
  if (parts.some((n) => Number.isNaN(n))) return 0;
  if (parts.length === 3) return (parts[0] * 3600 + parts[1] * 60 + parts[2]) * 1000;
  if (parts.length === 2) return (parts[0] * 60 + parts[1]) * 1000;
  return 0;
}

const TOKEN_RE = /(\*\*[^*]+\*\*|`[^`]+`|\[(?:\d{1,2}:)?\d{1,2}:\d{2}\])/g;

/**
 * Lightweight, XSS-safe inline formatter for Memory & Advisor cards:
 * - **keyword** -> subtle tinted bold highlight
 * - `metric/term` -> crisp monospace pill
 * - [MM:SS] -> clickable timestamp chip jumping to the left transcript timeline
 */
export const RichInlineText: React.FC<RichInlineTextProps> = React.memo(
  ({ text, onJumpTimeMs, className = '' }) => {
    if (!text) return null;
    const segments = text.split(TOKEN_RE);

    return (
      <span className={className}>
        {segments.map((seg, idx) => {
          if (!seg) return null;
          if (seg.startsWith('**') && seg.endsWith('**') && seg.length > 4) {
            return (
              <strong
                key={idx}
                className="rounded-[4px] px-1 py-[0.5px] font-semibold"
                style={{ background: 'var(--hl-bg)', color: 'var(--hl-fg)' }}
              >
                {seg.slice(2, -2)}
              </strong>
            );
          }
          if (seg.startsWith('`') && seg.endsWith('`') && seg.length > 2) {
            return (
              <code
                key={idx}
                className="font-mono-meta mx-[1px] rounded-[5px] px-1.5 py-[0.5px] text-[0.9em] font-medium"
                style={{ background: 'var(--code-chip-bg)', color: 'var(--code-chip-fg)' }}
              >
                {seg.slice(1, -1)}
              </code>
            );
          }
          if (seg.startsWith('[') && seg.endsWith(']') && /^\[(?:\d{1,2}:)?\d{1,2}:\d{2}\]$/.test(seg)) {
            const inner = seg.slice(1, -1);
            if (onJumpTimeMs) {
              return (
                <button
                  key={idx}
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
                key={idx}
                className="font-mono-meta mx-[2px] rounded-[5px] px-1 py-[0.5px] text-[0.86em]"
                style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
              >
                {inner}
              </span>
            );
          }
          return <React.Fragment key={idx}>{seg}</React.Fragment>;
        })}
      </span>
    );
  }
);
RichInlineText.displayName = 'RichInlineText';
