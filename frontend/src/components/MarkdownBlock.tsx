import React, { useMemo } from 'react';
import DOMPurify from 'dompurify';
import { marked } from 'marked';
import { parseTsToMs } from './RichInlineText';

interface MarkdownBlockProps {
  content: string;
  className?: string;
  onJumpTimeMs?: (ms: number) => void;
}

const MD_TS_RE =
  /\[((?:\d{1,2}:)?\d{1,3}:\d{2}(?:\s*[–—\-~]\s*(?:\d{1,2}:)?\d{1,3}:\d{2})?)\](?!\()/g;

/**
 * Turn [MM:SS] / [MM:SS–MM:SS] references outside HTML tags and <code> blocks into
 * clickable timeline jump chips across Copilot Chat & Post-Meeting Review reports!
 */
function injectTimestampChips(sanitizedHtml: string): string {
  // Split by HTML tags and skip inside <code>...</code> / <pre>...</pre>
  const parts = sanitizedHtml.split(/(<[^>]+>)/g);
  let codeDepth = 0;
  return parts
    .map((part) => {
      if (part.startsWith('<')) {
        const low = part.toLowerCase();
        if (low.startsWith('<code') || low.startsWith('<pre')) codeDepth += 1;
        else if (low.startsWith('</code') || low.startsWith('</pre')) codeDepth = Math.max(0, codeDepth - 1);
        return part;
      }
      if (codeDepth > 0 || !part.includes(':')) return part;
      return part.replace(MD_TS_RE, (_m, inner: string) => {
        const ms = parseTsToMs(inner);
        return `<button type="button" class="ts-jump-chip" data-jump-ms="${ms}" title="点击定位左侧 ${inner} 附近发言">${inner}</button>`;
      });
    })
    .join('');
}

export const MarkdownBlock: React.FC<MarkdownBlockProps> = React.memo(
  ({ content, className = '', onJumpTimeMs }) => {
    const safeHtml = useMemo(() => {
      const rawHtml = marked.parse(content || '', { async: false, breaks: true, gfm: true }) as string;
      const wrappedHtml = rawHtml
        .replace(/<table(\s|>)/gi, '<div class="table-scroll"><table$1')
        .replace(/<\/table>/gi, '</table></div>');
      const clean = DOMPurify.sanitize(wrappedHtml);
      if (!onJumpTimeMs) return clean;
      return DOMPurify.sanitize(injectTimestampChips(clean), {
        ADD_TAGS: ['button'],
        ADD_ATTR: ['data-jump-ms', 'type', 'title', 'class'],
      });
    }, [content, onJumpTimeMs]);

    const handleClick = (e: React.MouseEvent<HTMLDivElement>) => {
      if (!onJumpTimeMs) return;
      const target = (e.target as HTMLElement | null)?.closest?.('[data-jump-ms]') as HTMLElement | null;
      if (target) {
        const ms = Number(target.getAttribute('data-jump-ms'));
        if (Number.isFinite(ms)) {
          e.preventDefault();
          onJumpTimeMs(ms);
        }
      }
    };

    return (
      <div
        onClick={handleClick}
        className={`prose-editorial ${className}`.trim()}
        dangerouslySetInnerHTML={{ __html: safeHtml }}
      />
    );
  }
);

MarkdownBlock.displayName = 'MarkdownBlock';
