import React, { useMemo } from 'react';
import DOMPurify from 'dompurify';
import { marked } from 'marked';

interface MarkdownBlockProps {
  content: string;
  className?: string;
}

export const MarkdownBlock: React.FC<MarkdownBlockProps> = React.memo(({ content, className = '' }) => {
  const safeHtml = useMemo(() => {
    const rawHtml = marked.parse(content || '', { async: false, breaks: true }) as string;
    return DOMPurify.sanitize(rawHtml);
  }, [content]);

  return (
    <div
      className={`prose-editorial ${className}`.trim()}
      dangerouslySetInnerHTML={{ __html: safeHtml }}
    />
  );
});

MarkdownBlock.displayName = 'MarkdownBlock';
