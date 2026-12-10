import React, { useState } from 'react';
import { marked } from 'marked';
import { Check, Copy, Download, Loader2, RefreshCw, Sparkles } from 'lucide-react';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';

function renderMarkdownHtml(md: string): string {
  return marked.parse(md || '', { async: false, breaks: true }) as string;
}

function formatRecTime(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) {
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function formatLocalClock(iso?: string): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 16);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

function formatCardSpan(card: {
  range_start_ms?: number | null;
  range_end_ms?: number | null;
  created_at: string;
}): string {
  if (card.range_start_ms !== undefined && card.range_start_ms !== null) {
    const startStr = formatRecTime(card.range_start_ms);
    if (card.range_end_ms !== undefined && card.range_end_ms !== null) {
      const endStr = formatRecTime(card.range_end_ms);
      if (endStr !== startStr) return `${startStr} – ${endStr}`;
    }
    return startStr;
  }
  return formatLocalClock(card.created_at);
}

function tailSnippet(text: string, maxLen = 72): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= maxLen) return clean;
  return '…' + clean.slice(-maxLen);
}

export const AdvisorPanel: React.FC = () => {
  const {
    meeting,
    settings,
    advisorCards,
    latestDigest,
    advisorTab,
    setAdvisorTab,
    setMeeting,
    setSettings,
    highlightUtterance,
    pushToast,
  } = useMeetingStore();

  const [advisorBusy, setAdvisorBusy] = useState(false);
  const [digestBusy, setDigestBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [streamingReview, setStreamingReview] = useState('');
  const [reviewThinking, setReviewThinking] = useState('');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  if (!meeting) return null;

  const autoPush = settings?.pipeline.advisor_auto_push ?? true;

  const handleToggleAutoPush = async () => {
    if (!settings) return;
    const next = {
      ...settings,
      pipeline: { ...settings.pipeline, advisor_auto_push: !autoPush },
    };
    setSettings(next);
    try {
      await api.saveSettings({ pipeline: next.pipeline });
    } catch {
      // ignore
    }
  };

  const handleTriggerAdvisor = async () => {
    setAdvisorBusy(true);
    setAdvisorTab('advisor');
    try {
      await api.triggerAdvisor(meeting.id, { trigger_type: 'manual' });
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setAdvisorBusy(false);
    }
  };

  const handleRefreshDigest = async () => {
    setDigestBusy(true);
    try {
      await api.refreshDigest(meeting.id);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setDigestBusy(false);
    }
  };

  const handleGenerateReview = async () => {
    setReviewBusy(true);
    setStreamingReview('');
    setReviewThinking('');
    try {
      let acc = '';
      let thinkAcc = '';
      await api.streamReview(meeting.id, (evt) => {
        if (evt.type === 'thinking') {
          thinkAcc += String(evt.text || '');
          setReviewThinking(thinkAcc);
        } else if (evt.type === 'delta') {
          acc += String(evt.text || '');
          setStreamingReview(acc);
        } else if (evt.type === 'done') {
          const finalMd = String(evt.review_markdown || acc);
          setStreamingReview('');
          setReviewThinking('');
          setMeeting({ ...meeting, review_markdown: finalMd });
        } else if (evt.type === 'error') {
          pushToast('error', String(evt.message || '生成复盘失败'));
        }
      });
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setReviewBusy(false);
      setReviewThinking('');
    }
  };

  const handleCopyText = (key: string, text: string) => {
    navigator.clipboard.writeText(text);
    setCopiedKey(key);
    window.setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1400);
  };

  return (
    <section
      className="flex h-full flex-col overflow-hidden"
      style={{ background: 'var(--bg-canvas)' }}
    >
      {/* Top Pill Nav aligned to 56px */}
      <div className="flex h-14 shrink-0 items-center justify-between gap-2 px-4">
        <div
          className="inline-flex shrink-0 items-center gap-0.5 rounded-[12px] p-1"
          style={{ background: 'var(--surface)' }}
        >
          {(
            [
              { id: 'advisor', label: '参谋' },
              { id: 'digest', label: '脉络' },
              { id: 'review', label: '复盘' },
            ] as const
          ).map((t) => {
            const active = advisorTab === t.id;
            return (
              <button
                key={t.id}
                onClick={() => setAdvisorTab(t.id)}
                className={`tactile h-7 shrink-0 rounded-[8px] px-2.5 text-[12.5px] ${
                  active ? 'shadow-nav-pill font-semibold' : 'font-medium'
                }`}
                style={{
                  background: active ? 'var(--bg-canvas)' : 'transparent',
                  color: active ? 'var(--ink-primary)' : 'var(--ink-secondary)',
                }}
              >
                {t.label}
              </button>
            );
          })}
        </div>

        <div className="flex shrink-0 items-center gap-2 whitespace-nowrap">
          {advisorTab === 'advisor' && (
            <>
              <label
                className="flex shrink-0 cursor-pointer items-center gap-1.5 text-[12px]"
                style={{ color: 'var(--ink-secondary)' }}
              >
                <input
                  type="checkbox"
                  checked={autoPush}
                  onChange={handleToggleAutoPush}
                  className="accent-[var(--selected-badge)]"
                />
                <span>自动</span>
              </label>
              <button
                disabled={advisorBusy}
                onClick={handleTriggerAdvisor}
                className="tactile btn-cta inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
              >
                {advisorBusy ? (
                  <Loader2 size={12} className="animate-spin" />
                ) : (
                  <Sparkles size={12} />
                )}
                <span>分析</span>
              </button>
            </>
          )}
          {advisorTab === 'digest' && (
            <button
              disabled={digestBusy}
              onClick={handleRefreshDigest}
              className="tactile btn-surface inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
            >
              <RefreshCw size={12} className={digestBusy ? 'animate-spin' : ''} />
              <span>刷新</span>
            </button>
          )}
        </div>
      </div>

      {/* Main Content — 100% dedicated vertical canvas */}
      <div className="flex-1 overflow-y-auto px-4 pb-5">
        {/* TAB 1: Advisor */}
        {advisorTab === 'advisor' && (
          <div className="space-y-3">
            {advisorCards.length === 0 ? (
              <div
                className="rounded-[16px] p-7 text-center"
                style={{ background: 'var(--surface)' }}
              >
                <p className="text-[14px] font-medium" style={{ color: 'var(--ink-primary)' }}>
                  参谋待命
                </p>
                <p className="mt-1.5 text-[12.5px]" style={{ color: 'var(--ink-muted)' }}>
                  发言沉淀后自动提炼要点与英文追问
                </p>
              </div>
            ) : (
              advisorCards.map((card) => (
                <article
                  key={card.id}
                  className="rounded-[16px] p-4"
                  style={{ background: 'var(--surface)' }}
                >
                  <div className="mb-2.5 flex items-center justify-between gap-2">
                    <span
                      className="truncate rounded-[8px] px-2 py-0.5 text-[11.5px] font-semibold"
                      style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
                    >
                      {card.topic_tag || '洞察'}
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        const firstId = card.source_utterance_ids?.[0];
                        if (firstId) highlightUtterance(firstId);
                      }}
                      title={`对应录音区间（覆盖 ${card.source_utterance_ids?.length || 0} 条发言 · 生成于 ${formatLocalClock(card.created_at)}），点击定位左侧原文`}
                      className="tactile font-mono-meta shrink-0 rounded-[7px] bg-transparent px-1.5 py-0.5 text-[11px] hover:bg-[var(--bg-canvas)]"
                      style={{ color: 'var(--ink-muted)' }}
                    >
                      {formatCardSpan(card)}
                    </button>
                  </div>

                  <p className="text-[13.5px] leading-[1.68]" style={{ color: 'var(--ink-primary)' }}>
                    {card.insight_zh}
                  </p>

                  {card.questions && card.questions.length > 0 && (
                    <div className="mt-3.5 space-y-2.5">
                      {card.questions.map((q, idx) => {
                        const copyId = `${card.id}-${idx}`;
                        return (
                          <div key={copyId} className="space-y-1.5">
                            <p className="text-[12px] font-medium leading-relaxed" style={{ color: 'var(--ink-secondary)' }}>
                              {idx + 1}. {q.angle_zh}
                            </p>
                            <div
                              className="relative rounded-[12px] py-2.5 pl-3 pr-9"
                              style={{ background: 'var(--bg-canvas)' }}
                            >
                              <p
                                className="text-[14px] font-medium leading-[1.55]"
                                style={{ color: 'var(--ink-primary)' }}
                              >
                                “{q.speakable_en}”
                              </p>
                              <button
                                onClick={() => handleCopyText(copyId, q.speakable_en)}
                                title="复制"
                                className="tactile absolute right-2 top-2 rounded-[8px] bg-transparent p-1.5 hover:bg-[var(--surface)]"
                                style={{ color: 'var(--ink-muted)' }}
                              >
                                {copiedKey === copyId ? (
                                  <Check size={14} style={{ color: 'var(--correct-badge)' }} />
                                ) : (
                                  <Copy size={14} />
                                )}
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}

                  {card.perspective_zh && (
                    <p
                      className="mt-3 pt-2.5 text-[12px] leading-[1.6]"
                      style={{
                        color: 'var(--ink-secondary)',
                        borderTop: '1px solid var(--divider)',
                      }}
                    >
                      {card.perspective_zh}
                    </p>
                  )}
                </article>
              ))
            )}
          </div>
        )}

        {/* TAB 2: Live Digest */}
        {advisorTab === 'digest' && (
          <div className="space-y-3">
            {!latestDigest ? (
              <div
                className="rounded-[16px] p-7 text-center"
                style={{ background: 'var(--surface)' }}
              >
                <p className="text-[14px] font-medium" style={{ color: 'var(--ink-primary)' }}>
                  暂无脉络
                </p>
                <p className="mt-1.5 text-[12.5px]" style={{ color: 'var(--ink-muted)' }}>
                  点击右上角刷新生成
                </p>
              </div>
            ) : (
              <div className="space-y-4 rounded-[16px] p-4" style={{ background: 'var(--surface)' }}>
                <div>
                  <div className="flex items-center justify-between text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                    <span>当前议题</span>
                    <span className="font-mono-meta">
                      {latestDigest.covered_end_ms !== undefined && latestDigest.covered_end_ms !== null
                        ? `至 ${formatRecTime(latestDigest.covered_end_ms)} · `
                        : ''}
                      v{latestDigest.version}
                    </span>
                  </div>
                  <p className="mt-1 text-[14.5px] font-semibold leading-snug" style={{ color: 'var(--ink-primary)' }}>
                    {latestDigest.current_topic}
                  </p>
                </div>

                {latestDigest.key_points.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[11.5px] font-medium" style={{ color: 'var(--ink-muted)' }}>
                      要点
                    </div>
                    {latestDigest.key_points.map((kp, i) => (
                      <div
                        key={i}
                        className="rounded-[12px] px-3 py-2 text-[13px] leading-relaxed"
                        style={{ background: 'var(--bg-canvas)' }}
                      >
                        {kp.speaker && <strong className="mr-1 font-semibold">{kp.speaker}：</strong>}
                        <span style={{ color: 'var(--ink-body)' }}>{kp.point}</span>
                      </div>
                    ))}
                  </div>
                )}

                <div className="grid grid-cols-1 gap-2.5">
                  <div className="rounded-[12px] p-3" style={{ background: 'var(--correct-fill)' }}>
                    <div className="mb-1 text-[11.5px] font-semibold" style={{ color: 'var(--correct-ink)' }}>
                      共识
                    </div>
                    <ul className="m-0 list-none space-y-1 p-0 text-[12.5px]" style={{ color: 'var(--ink-body)' }}>
                      {latestDigest.consensus.length ? (
                        latestDigest.consensus.map((c, i) => <li key={i}>• {c}</li>)
                      ) : (
                        <li style={{ color: 'var(--ink-muted)' }}>—</li>
                      )}
                    </ul>
                  </div>

                  <div className="rounded-[12px] p-3" style={{ background: 'var(--missed-fill)' }}>
                    <div className="mb-1 text-[11.5px] font-semibold" style={{ color: 'var(--missed-ink)' }}>
                      待确认
                    </div>
                    <ul className="m-0 list-none space-y-1 p-0 text-[12.5px]" style={{ color: 'var(--ink-body)' }}>
                      {latestDigest.open_questions.length ? (
                        latestDigest.open_questions.map((q, i) => <li key={i}>• {q}</li>)
                      ) : (
                        <li style={{ color: 'var(--ink-muted)' }}>—</li>
                      )}
                    </ul>
                  </div>
                </div>

                {latestDigest.action_items.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[11.5px] font-medium" style={{ color: 'var(--ink-muted)' }}>
                      待办
                    </div>
                    {latestDigest.action_items.map((a, i) => (
                      <div
                        key={i}
                        className="flex items-start justify-between gap-2 rounded-[12px] px-3 py-2 text-[12.5px]"
                        style={{ background: 'var(--bg-canvas)' }}
                      >
                        <span>
                          <strong className="mr-1 font-semibold">{a.owner}：</strong>
                          {a.task}
                        </span>
                        <span className="font-mono-meta shrink-0 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                          {a.deadline}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* TAB 3: Review & Export */}
        {advisorTab === 'review' && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <button
                disabled={reviewBusy}
                onClick={handleGenerateReview}
                className="tactile btn-cta inline-flex h-8.5 items-center gap-1.5 rounded-[10px] px-3 text-[12.5px] font-medium"
              >
                {reviewBusy ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
                <span>{meeting.review_markdown ? '重新生成' : '生成复盘'}</span>
              </button>

              <a
                href={`/api/meetings/${meeting.id}/export?format=md`}
                className="tactile btn-surface inline-flex h-8.5 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium no-underline"
              >
                <Download size={12} /> Markdown
              </a>

              <a
                href={`/api/meetings/${meeting.id}/export?format=json`}
                className="tactile btn-surface inline-flex h-8.5 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium no-underline"
              >
                <Download size={12} /> JSON
              </a>
            </div>

            {streamingReview || meeting.review_markdown ? (
              <div
                className="prose-editorial rounded-[16px] p-4"
                style={{
                  background: streamingReview ? 'var(--selected-fill)' : 'var(--surface)',
                }}
                dangerouslySetInnerHTML={{
                  __html: renderMarkdownHtml(streamingReview || meeting.review_markdown),
                }}
              />
            ) : reviewBusy ? (
              <div
                className="space-y-1.5 rounded-[16px] p-4"
                style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
              >
                <div className="flex items-center gap-2 text-[12.5px] font-medium">
                  <Loader2 size={13} className="animate-spin shrink-0" />
                  <span>{reviewThinking ? '深度思考中…' : '正在整理复盘…'}</span>
                </div>
                {reviewThinking && (
                  <p className="m-0 text-[11.5px] leading-relaxed opacity-75">
                    {tailSnippet(reviewThinking, 96)}
                  </p>
                )}
              </div>
            ) : (
              <div
                className="rounded-[16px] p-7 text-center text-[13px]"
                style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
              >
                点击上方按钮生成结构化复盘
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
};
