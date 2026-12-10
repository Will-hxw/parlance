import React, { useEffect, useRef, useState } from 'react';
import { Check, Copy, Download, FileArchive, FileAudio, Loader2, RefreshCw, Sparkles } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import { MarkdownBlock } from './MarkdownBlock';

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
  } = useMeetingStore(
    useShallow((s) => ({
      meeting: s.meeting,
      settings: s.settings,
      advisorCards: s.advisorCards,
      latestDigest: s.latestDigest,
      advisorTab: s.advisorTab,
      setAdvisorTab: s.setAdvisorTab,
      setMeeting: s.setMeeting,
      setSettings: s.setSettings,
      highlightUtterance: s.highlightUtterance,
      pushToast: s.pushToast,
    }))
  );

  const [advisorBusy, setAdvisorBusy] = useState(false);
  const [digestBusy, setDigestBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const [audioExportBusy, setAudioExportBusy] = useState(false);
  const [mdExportBusy, setMdExportBusy] = useState(false);
  const [streamingReview, setStreamingReview] = useState('');
  const [reviewThinking, setReviewThinking] = useState('');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const reviewAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      reviewAbortRef.current?.abort();
      reviewAbortRef.current = null;
    };
  }, []);

  if (!meeting) return null;

  const autoPush = settings?.pipeline.advisor_auto_push ?? true;

  const handleToggleAutoPush = async () => {
    if (!settings) return;
    const prev = settings;
    const next = {
      ...settings,
      pipeline: { ...settings.pipeline, advisor_auto_push: !autoPush },
    };
    setSettings(next);
    try {
      await api.saveSettings({ pipeline: next.pipeline });
    } catch (err) {
      setSettings(prev);
      pushToast('error', `切换自动推送失败：${(err as Error).message}`);
    }
  };

  const handleTriggerAdvisor = async () => {
    if (advisorBusy) return;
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
    if (digestBusy) return;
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
    if (reviewBusy) return;
    const targetMeetingId = meeting.id;
    reviewAbortRef.current?.abort();
    const ctrl = new AbortController();
    reviewAbortRef.current = ctrl;

    setReviewBusy(true);
    setStreamingReview('');
    setReviewThinking('');
    try {
      let acc = '';
      let thinkAcc = '';
      await api.streamReview(
        targetMeetingId,
        (evt) => {
          if (ctrl.signal.aborted) return;
          if (evt.type === 'thinking') {
            thinkAcc += String(evt.text || '');
            setReviewThinking(thinkAcc);
          } else if (evt.type === 'delta') {
            acc += String(evt.text || '');
            setStreamingReview(acc);
          } else if (evt.type === 'done') {
            const finalMd = String(evt.review_markdown || acc);
            const state = useMeetingStore.getState();
            if (state.activeMeetingId === targetMeetingId && state.meeting) {
              setMeeting({ ...state.meeting, review_markdown: finalMd });
            }
          } else if (evt.type === 'error') {
            pushToast('error', String(evt.message || '生成复盘失败'));
          }
        },
        ctrl.signal
      );
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        pushToast('error', (err as Error).message);
      }
    } finally {
      if (reviewAbortRef.current === ctrl) {
        reviewAbortRef.current = null;
      }
      setReviewBusy(false);
      setStreamingReview('');
      setReviewThinking('');
    }
  };

  const handleDownloadArchive = async () => {
    if (archiveBusy) return;
    setArchiveBusy(true);
    try {
      await api.downloadArchiveZip(meeting.id, meeting.title);
      pushToast('info', '完整档案 ZIP 已开始下载');
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setArchiveBusy(false);
    }
  };

  const handleDownloadAudio = async () => {
    if (audioExportBusy) return;
    setAudioExportBusy(true);
    try {
      await api.downloadMeetingAudio(meeting.id, meeting.title);
      pushToast('info', '完整录音已开始下载');
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setAudioExportBusy(false);
    }
  };

  const handleDownloadMd = async () => {
    if (mdExportBusy) return;
    setMdExportBusy(true);
    try {
      await api.downloadMeetingMarkdown(meeting.id, meeting.title);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setMdExportBusy(false);
    }
  };

  const handleCopyText = async (key: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1400);
    } catch {
      pushToast('error', '复制失败，请手动选中复制');
    }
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
                  className="rounded-[16px] p-[18px]"
                  style={{ background: 'var(--surface)' }}
                >
                  <div className="mb-3 flex items-center justify-between gap-2">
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

                  <p className="text-[14px] leading-[1.78]" style={{ color: 'var(--ink-primary)' }}>
                    {card.insight_zh}
                  </p>

                  {card.questions && card.questions.length > 0 && (
                    <div className="mt-4 space-y-3">
                      <div
                        className="text-[11px] font-medium tracking-wide"
                        style={{ color: 'var(--ink-muted)' }}
                      >
                        建议追问
                      </div>
                      {card.questions.map((q, idx) => {
                        const copyId = `${card.id}-${idx}`;
                        return (
                          <div key={copyId} className="space-y-1.5">
                            <p
                              className="text-[12.5px] leading-[1.65]"
                              style={{ color: 'var(--ink-secondary)' }}
                            >
                              {idx + 1}. {q.angle_zh}
                            </p>
                            <div
                              className="relative rounded-[12px] py-3 pl-3.5 pr-10"
                              style={{ background: 'var(--bg-canvas)' }}
                            >
                              <p
                                className="text-[14px] font-medium leading-[1.62]"
                                style={{ color: 'var(--ink-primary)' }}
                              >
                                “{q.speakable_en}”
                              </p>
                              <button
                                onClick={() => handleCopyText(copyId, q.speakable_en)}
                                title="复制"
                                className="tactile absolute right-2 top-2.5 rounded-[8px] bg-transparent p-1.5 hover:bg-[var(--surface)]"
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
                    <div
                      className="mt-4 pt-3 text-[12.5px] leading-[1.72]"
                      style={{
                        color: 'var(--ink-secondary)',
                        borderTop: '1px solid var(--divider)',
                      }}
                    >
                      <span
                        className="mr-1.5 font-semibold"
                        style={{ color: 'var(--ink-muted)' }}
                      >
                        补充
                      </span>
                      {card.perspective_zh}
                    </div>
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
              <div className="space-y-5 rounded-[16px] p-[18px]" style={{ background: 'var(--surface)' }}>
                {/* Main Thread Header */}
                <div
                  className="pb-3.5"
                  style={{ borderBottom: '1px solid var(--divider)' }}
                >
                  <div className="flex items-center justify-between text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                    <span>会议主线</span>
                    <span className="font-mono-meta">
                      {latestDigest.covered_end_ms !== undefined && latestDigest.covered_end_ms !== null
                        ? `至 ${formatRecTime(latestDigest.covered_end_ms)} · `
                        : ''}
                      v{latestDigest.version}
                    </span>
                  </div>
                  <p className="mt-1.5 text-[15px] font-semibold leading-[1.45]" style={{ color: 'var(--ink-primary)' }}>
                    {latestDigest.current_topic}
                  </p>
                </div>

                {/* Chronological Logic Flow (no Speaker 1/2 stacking) */}
                {latestDigest.key_points.length > 0 && (
                  <div className="relative space-y-4 pl-4">
                    <div
                      className="absolute bottom-2 left-[5px] top-2 w-[1.5px] rounded-full"
                      style={{ background: 'var(--progress-track)' }}
                    />
                    {latestDigest.key_points.map((kp, i) => {
                      const isStructured = Boolean(kp.title);
                      return (
                        <div key={i} className="relative">
                          <span
                            className="absolute -left-[15px] top-[6px] h-[9px] w-[9px] rounded-full"
                            style={{
                              background:
                                i === latestDigest.key_points.length - 1
                                  ? 'var(--selected-badge)'
                                  : 'var(--ink-muted)',
                              boxShadow: '0 0 0 3px var(--surface)',
                            }}
                          />
                          {isStructured ? (
                            <div className="space-y-1.5">
                              <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                                {kp.stage && (
                                  <span
                                    className="font-mono-meta text-[11px]"
                                    style={{ color: 'var(--ink-muted)' }}
                                  >
                                    {kp.stage}
                                  </span>
                                )}
                                <h4
                                  className="m-0 text-[13.5px] font-semibold leading-snug"
                                  style={{ color: 'var(--ink-primary)' }}
                                >
                                  {kp.title}
                                </h4>
                              </div>
                              {kp.summary && (
                                <p
                                  className="m-0 text-[13px] leading-[1.72]"
                                  style={{ color: 'var(--ink-body)' }}
                                >
                                  {kp.summary}
                                </p>
                              )}
                              {kp.points && kp.points.length > 0 && (
                                <ul
                                  className="m-0 list-none space-y-1 pt-0.5 pl-0 text-[12.5px] leading-[1.68]"
                                  style={{ color: 'var(--ink-secondary)' }}
                                >
                                  {kp.points.map((pt, pi) => (
                                    <li key={pi} className="flex items-start gap-1.5">
                                      <span className="mt-[2px] shrink-0 opacity-50">·</span>
                                      <span>{pt}</span>
                                    </li>
                                  ))}
                                </ul>
                              )}
                            </div>
                          ) : (
                            <p
                              className="m-0 text-[13px] leading-[1.72]"
                              style={{ color: 'var(--ink-body)' }}
                            >
                              {kp.point}
                            </p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}

                {/* Compact Consensus / Open Questions / Actions (only render non-empty sections) */}
                {(latestDigest.consensus.length > 0 || latestDigest.open_questions.length > 0) && (
                  <div className="grid grid-cols-1 gap-2.5 pt-1">
                    {latestDigest.consensus.length > 0 && (
                      <div className="rounded-[12px] p-3" style={{ background: 'var(--correct-fill)' }}>
                        <div className="mb-1.5 text-[11.5px] font-semibold" style={{ color: 'var(--correct-ink)' }}>
                          已达成共识
                        </div>
                        <ul className="m-0 list-none space-y-1.5 p-0 text-[12.5px] leading-[1.65]" style={{ color: 'var(--ink-body)' }}>
                          {latestDigest.consensus.map((c, i) => (
                            <li key={i}>• {c}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {latestDigest.open_questions.length > 0 && (
                      <div className="rounded-[12px] p-3" style={{ background: 'var(--missed-fill)' }}>
                        <div className="mb-1.5 text-[11.5px] font-semibold" style={{ color: 'var(--missed-ink)' }}>
                          待确认
                        </div>
                        <ul className="m-0 list-none space-y-1.5 p-0 text-[12.5px] leading-[1.65]" style={{ color: 'var(--ink-body)' }}>
                          {latestDigest.open_questions.map((q, i) => (
                            <li key={i}>• {q}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                )}

                {latestDigest.action_items.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-[11.5px] font-medium" style={{ color: 'var(--ink-muted)' }}>
                      下一步待办
                    </div>
                    {latestDigest.action_items.map((a, i) => (
                      <div
                        key={i}
                        className="flex items-start justify-between gap-2 rounded-[12px] px-3 py-2.5 text-[12.5px] leading-[1.6]"
                        style={{ background: 'var(--bg-canvas)' }}
                      >
                        <span>
                          {a.owner && a.owner !== '待定' && (
                            <strong className="mr-1 font-semibold">{a.owner}：</strong>
                          )}
                          {a.task}
                        </span>
                        {a.deadline && a.deadline !== '待定' && (
                          <span className="font-mono-meta shrink-0 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                            {a.deadline}
                          </span>
                        )}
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
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                disabled={reviewBusy}
                onClick={handleGenerateReview}
                className="tactile btn-cta inline-flex h-8.5 items-center gap-1.5 rounded-[10px] px-3 text-[12.5px] font-medium"
              >
                {reviewBusy ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
                <span>{meeting.review_markdown ? '重新生成' : '生成总结'}</span>
              </button>

              <button
                disabled={archiveBusy || reviewBusy}
                onClick={handleDownloadArchive}
                title="一键打包：AI 综合总结报告 + 精美双语实录 + 会议信息与术语表 + 完整录音 MP3 + 原始背景文档与截图 + JSON"
                className="tactile inline-flex h-8.5 items-center gap-1.5 rounded-[10px] px-3 text-[12.5px] font-medium"
                style={{
                  background: 'var(--selected-fill)',
                  color: 'var(--selected-ink)',
                }}
              >
                {archiveBusy ? <Loader2 size={13} className="animate-spin" /> : <FileArchive size={13} />}
                <span>{archiveBusy ? '打包中…' : '打包 ZIP'}</span>
              </button>

              <button
                type="button"
                disabled={audioExportBusy}
                onClick={handleDownloadAudio}
                className="tactile btn-surface inline-flex h-8.5 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
              >
                {audioExportBusy ? <Loader2 size={12} className="animate-spin" /> : <FileAudio size={12} />} MP3
              </button>

              <button
                type="button"
                disabled={mdExportBusy}
                onClick={handleDownloadMd}
                className="tactile btn-surface inline-flex h-8.5 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
              >
                {mdExportBusy ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />} MD
              </button>
            </div>

            {reviewBusy && !streamingReview && (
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
            )}

            {streamingReview || meeting.review_markdown ? (
              <div
                className="rounded-[16px] p-4"
                style={{
                  background: streamingReview ? 'var(--selected-fill)' : 'var(--surface)',
                }}
              >
                <MarkdownBlock content={streamingReview || meeting.review_markdown} />
              </div>
            ) : !reviewBusy ? (
              <div
                className="rounded-[16px] p-7 text-center text-[13px]"
                style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
              >
                点击上方按钮生成结构化复盘
              </div>
            ) : null}
          </div>
        )}
      </div>
    </section>
  );
};
