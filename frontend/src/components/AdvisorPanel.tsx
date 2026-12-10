import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Copy,
  Download,
  FileArchive,
  FileAudio,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Square,
} from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import type { AdvisorQuestion, DigestNode } from '../types/meeting';
import { MarkdownBlock } from './MarkdownBlock';
import { RichInlineText, parseTsToMs } from './RichInlineText';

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

function resolveSectionJumpMs(startMs?: number, rangeStr?: string): number {
  if (typeof startMs === 'number' && startMs > 0) return startMs;
  if (rangeStr) return parseTsToMs(rangeStr);
  return 0;
}

function tailSnippet(text: string, maxLen = 72): string {
  const clean = text.replace(/\s+/g, ' ').trim();
  if (clean.length <= maxLen) return clean;
  return '…' + clean.slice(-maxLen);
}

const NODE_TAG_META: Record<
  Exclude<NonNullable<DigestNode['tag']>, ''>,
  { label: string; bg: string; fg: string; dot: string }
> = {
  core: { label: '核心', bg: 'var(--selected-fill)', fg: 'var(--selected-ink)', dot: 'var(--selected-badge)' },
  decision: { label: '拍板', bg: 'var(--correct-fill)', fg: 'var(--correct-ink)', dot: 'var(--correct-badge)' },
  metric: { label: '指标', bg: 'var(--spk-plum-bg)', fg: 'var(--spk-plum-fg)', dot: 'var(--spk-plum-fg)' },
  risk: { label: '风险', bg: 'var(--missed-fill)', fg: 'var(--missed-ink)', dot: 'var(--missed-badge)' },
  tension: { label: '分歧', bg: 'var(--wrong-fill)', fg: 'var(--wrong-ink)', dot: 'var(--wrong-badge)' },
};

const TOPIC_STATUS_META: Record<
  'active' | 'concluded' | 'revisited',
  { label: string; bg: string; fg: string }
> = {
  active: { label: '讨论中', bg: 'var(--selected-fill)', fg: 'var(--selected-ink)' },
  revisited: { label: '回绕补充', bg: 'var(--missed-fill)', fg: 'var(--missed-ink)' },
  concluded: { label: '已收敛', bg: 'var(--correct-fill)', fg: 'var(--correct-ink)' },
};

const QUESTION_KIND_META: Record<
  NonNullable<AdvisorQuestion['kind']>,
  { label: string; bg: string; fg: string }
> = {
  unclear: { label: '没讲清', bg: 'var(--selected-fill)', fg: 'var(--selected-ink)' },
  risk: { label: '漏洞风险', bg: 'var(--missed-fill)', fg: 'var(--missed-ink)' },
  contradiction: { label: '前后矛盾', bg: 'var(--wrong-fill)', fg: 'var(--wrong-ink)' },
  followup: { label: '顺势追问', bg: 'var(--spk-plum-bg)', fg: 'var(--spk-plum-fg)' },
};

/** Detect leading semantic prefix like **潜台词：** / **漏洞：** / **矛盾：** to render crisp colored dots like Memory view */
function getLogicDotColor(text: string): string {
  const t = text.trim();
  if (/^\*\*(?:直接冲突|前后矛盾|矛盾|冲突)/.test(t)) return 'var(--wrong-badge)';
  if (/^\*\*(?:漏洞|风险|盲区|隐患|未提及|坑)/.test(t)) return 'var(--missed-badge)';
  if (/^\*\*(?:潜台词|弦外之音|真实意图|言下之意)/.test(t)) return 'var(--spk-plum-fg)';
  if (/^\*\*(?:核心|结论|拍板|共识)/.test(t)) return 'var(--correct-badge)';
  return 'var(--selected-badge)';
}

export const AdvisorPanel: React.FC = () => {
  const {
    meeting,
    settings,
    advisorCards,
    latestDigest,
    advisorTab,
    advisorBusyByMeeting,
    setAdvisorTab,
    setAdvisorBusy,
    setMeeting,
    prependAdvisorCard,
    setLatestDigest,
    highlightUtterance,
    jumpToTimeMs,
    pushToast,
  } = useMeetingStore(
    useShallow((s) => ({
      meeting: s.meeting,
      settings: s.settings,
      advisorCards: s.advisorCards,
      latestDigest: s.latestDigest,
      advisorTab: s.advisorTab,
      advisorBusyByMeeting: s.advisorBusyByMeeting,
      setAdvisorTab: s.setAdvisorTab,
      setAdvisorBusy: s.setAdvisorBusy,
      setMeeting: s.setMeeting,
      prependAdvisorCard: s.prependAdvisorCard,
      setLatestDigest: s.setLatestDigest,
      highlightUtterance: s.highlightUtterance,
      jumpToTimeMs: s.jumpToTimeMs,
      pushToast: s.pushToast,
    }))
  );

  const [advisorFocusHint, setAdvisorFocusHint] = useState('');
  const [advisorElapsedSec, setAdvisorElapsedSec] = useState(0);
  const [digestBusy, setDigestBusy] = useState(false);
  const [reviewBusy, setReviewBusy] = useState(false);
  const [archiveBusy, setArchiveBusy] = useState(false);
  const [audioExportBusy, setAudioExportBusy] = useState(false);
  const [mdExportBusy, setMdExportBusy] = useState(false);
  const [streamingReview, setStreamingReview] = useState('');
  const [interruptedReview, setInterruptedReview] = useState('');
  const [reviewThinking, setReviewThinking] = useState('');
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const reviewAbortRef = useRef<AbortController | null>(null);

  const advisorBusy = Boolean(meeting && advisorBusyByMeeting[meeting.id]);

  useEffect(() => {
    return () => {
      reviewAbortRef.current?.abort();
      reviewAbortRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!advisorBusy) {
      setAdvisorElapsedSec(0);
      return;
    }
    const t0 = Date.now();
    const id = window.setInterval(() => {
      setAdvisorElapsedSec(Math.floor((Date.now() - t0) / 1000));
    }, 1000);
    return () => clearInterval(id);
  }, [advisorBusy]);

  if (!meeting) return null;

  const digestIntervalMin = Math.max(
    1,
    Math.round((settings?.pipeline?.digest_interval_sec ?? 300) / 60)
  );

  const handleTriggerAdvisor = async () => {
    if (advisorBusy) return;
    const targetMeetingId = meeting.id;
    setAdvisorBusy(targetMeetingId, true);
    setAdvisorTab('advisor');
    const hint = advisorFocusHint.trim();
    try {
      const res = await api.triggerAdvisor(targetMeetingId, {
        trigger_type: 'manual',
        action_hint: hint,
      });
      if (res.card) {
        prependAdvisorCard(res.card);
      }
      if (hint) setAdvisorFocusHint('');
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setAdvisorBusy(targetMeetingId, false);
    }
  };

  const handleRefreshDigest = async () => {
    if (digestBusy) return;
    const targetMeetingId = meeting.id;
    setDigestBusy(true);
    try {
      const res = await api.refreshDigest(targetMeetingId);
      if (res.digest) {
        setLatestDigest(res.digest);
        if (res.digest.refresh_status === 'unchanged') {
          pushToast('info', '已是最新脉络，暂无新增发言');
        } else if (res.digest.refresh_status === 'noise_filtered') {
          const note = res.digest.filtered_noise_note ? `（${res.digest.filtered_noise_note}）` : '';
          pushToast('info', `已过滤本段闲聊垃圾时间${note}`);
        } else {
          pushToast('info', `脉络 Memory 已更新至 v${res.digest.version}`);
        }
      }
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
    setInterruptedReview('');
    setReviewThinking('');
    let acc = '';
    let gotDone = false;
    try {
      let thinkAcc = '';
      let lastRenderAt = 0;
      await api.streamReview(
        targetMeetingId,
        (evt) => {
          if (ctrl.signal.aborted) return;
          if (evt.type === 'thinking') {
            thinkAcc += String(evt.text || '');
            setReviewThinking(thinkAcc);
          } else if (evt.type === 'delta') {
            acc += String(evt.text || '');
            const now = Date.now();
            if (now - lastRenderAt >= 80) {
              lastRenderAt = now;
              setStreamingReview(acc);
            }
          } else if (evt.type === 'done') {
            gotDone = true;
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
      if (!gotDone && acc) {
        setInterruptedReview(acc);
      }
    } catch (err) {
      if (acc) {
        setInterruptedReview(acc);
      }
      if ((err as Error).name === 'AbortError') {
        pushToast('info', '已停止生成复盘');
      } else {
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

  const handleStopReview = () => {
    reviewAbortRef.current?.abort();
  };

  const handleDownloadArchive = async () => {
    if (archiveBusy) return;
    const targetMeetingId = meeting.id;
    const hadReview = Boolean((meeting.review_markdown || '').trim());
    setArchiveBusy(true);
    if (!hadReview) {
      pushToast('info', '尚未生成复盘报告，正在先生成终极 Report 并打包完整 ZIP（约需 30~90 秒）…');
    }
    try {
      const { reviewFallback } = await api.downloadArchiveZip(targetMeetingId, meeting.title);
      if (reviewFallback) {
        pushToast('warning', 'AI 报告生成暂时失败，已自动降级为离线汇总并完成 ZIP 归档下载');
      } else {
        pushToast('info', '完整档案 ZIP 已开始下载');
      }
      if (!hadReview && useMeetingStore.getState().activeMeetingId === targetMeetingId) {
        const snap = await api.getSnapshot(targetMeetingId).catch(() => null);
        if (snap && useMeetingStore.getState().activeMeetingId === targetMeetingId) {
          setMeeting(snap.meeting);
        }
      }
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

  const renderQuestionList = (
    questions: AdvisorQuestion[],
    keyPrefix: string,
    innerCardBg: string
  ) => {
    if (!questions.length) return null;
    return (
      <div className="space-y-2.5 pt-2.5" style={{ borderTop: '1px solid var(--divider)' }}>
        {questions.map((q, idx) => {
          const copyEnId = `${keyPrefix}-en-${idx}`;
          const copyZhId = `${keyPrefix}-zh-${idx}`;
          const kindMeta = q.kind ? QUESTION_KIND_META[q.kind] : null;
          const enText = (q.speakable_en || '').trim();
          const zhText = (q.ask_zh || '').trim();
          return (
            <div key={`${keyPrefix}-q-${idx}`} className="space-y-1.5">
              <div className="flex items-start gap-1.5 text-[12px] leading-[1.58]">
                {kindMeta && (
                  <span
                    className="mt-[2px] shrink-0 rounded-[5px] px-1.5 py-[1px] text-[10px] font-semibold"
                    style={{ background: kindMeta.bg, color: kindMeta.fg }}
                  >
                    {kindMeta.label}
                  </span>
                )}
                <span style={{ color: 'var(--ink-secondary)' }}>
                  <RichInlineText text={q.angle_zh} onJumpTimeMs={jumpToTimeMs} />
                </span>
              </div>

              {(zhText || enText) && (
                <div
                  className="overflow-hidden rounded-[10px]"
                  style={{ background: innerCardBg }}
                >
                  {zhText && (
                    <div
                      className="relative py-2 pl-3 pr-8 text-[12.5px] leading-[1.58]"
                      style={{ color: 'var(--ink-primary)' }}
                    >
                      <span>{zhText}</span>
                      <button
                        onClick={() => handleCopyText(copyZhId, zhText)}
                        title="复制中文问法"
                        className="tactile absolute right-1.5 top-1.5 rounded-[7px] bg-transparent p-1 hover:bg-[var(--bg-canvas)]"
                        style={{ color: 'var(--ink-muted)' }}
                      >
                        {copiedKey === copyZhId ? (
                          <Check size={12} style={{ color: 'var(--correct-badge)' }} />
                        ) : (
                          <Copy size={12} />
                        )}
                      </button>
                    </div>
                  )}

                  {enText && (
                    <div
                      className="relative py-2 pl-3 pr-8"
                      style={{
                        borderTop: zhText ? '1px solid var(--divider)' : 'none',
                      }}
                    >
                      <p
                        className="m-0 text-[12.5px] font-medium leading-[1.58]"
                        style={{ color: 'var(--ink-primary)' }}
                      >
                        “{enText}”
                      </p>
                      <button
                        onClick={() => handleCopyText(copyEnId, enText)}
                        title="复制英文口语"
                        className="tactile absolute right-1.5 top-1.5 rounded-[7px] bg-transparent p-1 hover:bg-[var(--bg-canvas)]"
                        style={{ color: 'var(--ink-muted)' }}
                      >
                        {copiedKey === copyEnId ? (
                          <Check size={12} style={{ color: 'var(--correct-badge)' }} />
                        ) : (
                          <Copy size={12} />
                        )}
                      </button>
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    );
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
            <button
              disabled={advisorBusy}
              onClick={handleTriggerAdvisor}
              title="基于全场实录、详细文档、脉络与过往参谋，按事件分块理顺逻辑并给出中英文追问"
              className="tactile btn-cta inline-flex h-8 shrink-0 items-center gap-1.5 rounded-[10px] px-3 text-[12px] font-medium"
            >
              {advisorBusy ? (
                <Loader2 size={12} className="animate-spin" />
              ) : (
                <Sparkles size={12} />
              )}
              <span>{advisorBusy ? `把关中 ${advisorElapsedSec}s` : '理清 & 把关'}</span>
            </button>
          )}
          {advisorTab === 'digest' && (
            <button
              disabled={digestBusy}
              onClick={handleRefreshDigest}
              className="tactile btn-surface inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
            >
              <RefreshCw size={12} className={digestBusy ? 'animate-spin' : ''} />
              <span>{digestBusy ? '更新中…' : '刷新'}</span>
            </button>
          )}
        </div>
      </div>

      {/* Main Content — 100% dedicated vertical canvas */}
      <div className="flex-1 overflow-y-auto px-4 pb-5">
        {/* TAB 1: Active On-Demand Advisor (v2 — Pure 2-Block Per-Event Taste) */}
        {advisorTab === 'advisor' && (
          <div className="space-y-3">
            {/* Optional focus bar */}
            <div className="flex items-center gap-1.5">
              <input
                value={advisorFocusHint}
                onChange={(e) => setAdvisorFocusHint(e.target.value)}
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === 'Enter' && !advisorBusy) handleTriggerAdvisor();
                }}
                placeholder="补充想重点把关的方向（可选），留空直接理清当前进展"
                className="input-flat h-8.5 px-3 text-[12px]"
              />
            </div>

            {advisorBusy && (
              <div
                className="flex items-center justify-between gap-2 rounded-[14px] px-4 py-3 text-[12.5px] font-medium"
                style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
              >
                <div className="flex items-center gap-2">
                  <Loader2 size={13} className="animate-spin shrink-0" />
                  <span>正在结合全场实录、脉络与详细文档深度剖析…</span>
                </div>
                <span className="font-mono-meta text-[11px] opacity-80">{advisorElapsedSec}s</span>
              </div>
            )}

            {advisorCards.length === 0 ? (
              <div
                className="rounded-[16px] p-7 text-center"
                style={{ background: 'var(--surface)' }}
              >
                <p className="text-[14px] font-medium" style={{ color: 'var(--ink-primary)' }}>
                  随时按需把关
                </p>
                <p className="mt-1.5 text-[12.5px] leading-relaxed" style={{ color: 'var(--ink-muted)' }}>
                  听糊涂、准备提问或想查漏补缺时，点右上角「理清 & 把关」
                  <br />
                  按事件分块理清逻辑链条（融入潜台词与风险），并附 0~N 个中英文追问
                </p>
              </div>
            ) : (
              advisorCards.map((card, cardIdx) => {
                const isLatest = cardIdx === 0;
                const innerBg = 'var(--bg-canvas)';
                const hasSections = Array.isArray(card.sections) && card.sections.length > 0;
                const hasLegacyGaps = Array.isArray(card.gaps_and_advice) && card.gaps_and_advice.length > 0;
                const hasCardQuestions = Array.isArray(card.questions) && card.questions.length > 0;

                return (
                  <article
                    key={card.id}
                    className="space-y-3 rounded-[16px] p-4 transition-colors"
                    style={{
                      background: 'var(--surface)',
                      boxShadow: isLatest ? 'inset 0 0 0 1px var(--advisor-latest-border)' : 'none',
                    }}
                  >
                    {/* Card Header — matches clean Memory card visual grammar */}
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 items-center gap-1.5">
                        {isLatest && (
                          <span
                            className="shrink-0 rounded-[5px] px-1.5 py-[1px] text-[10px] font-semibold"
                            style={{ background: 'var(--cta-bg)', color: 'var(--cta-ink)' }}
                          >
                            最新
                          </span>
                        )}
                        <span
                          className="truncate rounded-[7px] px-2 py-0.5 text-[11.5px] font-semibold"
                          style={{
                            background: 'var(--selected-fill)',
                            color: 'var(--selected-ink)',
                          }}
                        >
                          {card.topic_tag || '阶段把关'}
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={() => {
                          const firstId = card.source_utterance_ids?.[0];
                          if (firstId) highlightUtterance(firstId);
                          else if (card.range_start_ms != null) jumpToTimeMs(card.range_start_ms);
                        }}
                        title={`对应进展区间（覆盖 ${card.source_utterance_ids?.length || 0} 条发言 · ${formatLocalClock(card.created_at)}），点击定位左侧原文`}
                        className="tactile font-mono-meta shrink-0 rounded-[7px] px-2 py-0.5 text-[10.5px]"
                        style={{ background: 'var(--bg-canvas)', color: 'var(--ink-secondary)' }}
                      >
                        {formatCardSpan(card)}
                      </button>
                    </div>

                    {/* Concise One-line Orientation */}
                    <p className="m-0 text-[13px] leading-[1.68]" style={{ color: 'var(--ink-secondary)' }}>
                      <RichInlineText text={card.insight_zh} onJumpTimeMs={jumpToTimeMs} />
                    </p>

                    {/* Distinct Event Sections: Strictly 2 Blocks Each (Logic Chain + 0..N Bilingual Questions) */}
                    {hasSections && (
                      <div className="space-y-2.5">
                        {card.sections!.map((sec, si) => {
                          const secQuestions = Array.isArray(sec.questions) ? sec.questions : [];
                          const secJumpMs = resolveSectionJumpMs(sec.start_ms, sec.time_range);
                          return (
                            <div
                              key={si}
                              className="space-y-2.5 rounded-[12px] p-3.5"
                              style={{ background: innerBg }}
                            >
                              {/* Block 1: Event Logic Chain Summary (Subtext/Risks/Contradictions woven naturally inside) */}
                              <div className="space-y-2">
                                <div className="space-y-1">
                                  <div className="flex items-center justify-between gap-2">
                                    <span
                                      className="font-mono-meta shrink-0 rounded-[5px] px-1.5 py-[1px] text-[10px] font-semibold"
                                      style={{ background: 'var(--cta-bg)', color: 'var(--cta-ink)' }}
                                    >
                                      {String(si + 1).padStart(2, '0')}
                                    </span>
                                    {sec.time_range && (
                                      <button
                                        type="button"
                                        onClick={() => jumpToTimeMs(secJumpMs)}
                                        title="点击跳到左侧对应录音位置"
                                        className="tactile font-mono-meta shrink-0 rounded-[6px] px-1.5 py-0.5 text-[10.5px]"
                                        style={{ background: 'var(--surface)', color: 'var(--selected-ink)' }}
                                      >
                                        {sec.time_range}
                                      </button>
                                    )}
                                  </div>
                                  <h4
                                    className="m-0 text-[13.5px] font-semibold leading-snug"
                                    style={{ color: 'var(--ink-primary)' }}
                                  >
                                    {sec.title}
                                  </h4>
                                </div>

                                <p
                                  className="m-0 text-[12.5px] font-medium leading-[1.66]"
                                  style={{ color: 'var(--ink-primary)' }}
                                >
                                  <RichInlineText text={sec.tldr} onJumpTimeMs={jumpToTimeMs} />
                                </p>

                                {sec.logic_points && sec.logic_points.length > 0 && (
                                  <ul
                                    className="m-0 list-none space-y-1.5 p-0 text-[12.5px] leading-[1.68]"
                                    style={{ color: 'var(--ink-body)' }}
                                  >
                                    {sec.logic_points.map((pt, pi) => (
                                      <li key={pi} className="flex items-start gap-2">
                                        <span
                                          className="mt-[8px] h-[5px] w-[5px] shrink-0 rounded-full"
                                          style={{ background: getLogicDotColor(pt), opacity: 0.85 }}
                                        />
                                        <span>
                                          <RichInlineText text={pt} onJumpTimeMs={jumpToTimeMs} />
                                        </span>
                                      </li>
                                    ))}
                                  </ul>
                                )}

                                {/* Legacy pre-upgrade subtext box ONLY for older stored cards */}
                                {sec.subtext_and_risks && sec.subtext_and_risks.length > 0 && (
                                  <div
                                    className="space-y-1 rounded-[10px] px-3 py-2 text-[12px] leading-[1.64]"
                                    style={{
                                      background: 'var(--missed-fill)',
                                      borderLeft: '2.5px solid var(--missed-badge)',
                                      color: 'var(--ink-body)',
                                    }}
                                  >
                                    <div
                                      className="flex items-center gap-1 text-[11px] font-semibold"
                                      style={{ color: 'var(--missed-ink)' }}
                                    >
                                      <AlertTriangle size={11} />
                                      <span>潜台词 · 风险与矛盾</span>
                                    </div>
                                    {sec.subtext_and_risks.map((rk, ri) => (
                                      <div key={ri}>
                                        <RichInlineText text={rk} onJumpTimeMs={jumpToTimeMs} />
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </div>

                              {/* Block 2: 0..N Bilingual Follow-up Questions for this exact event */}
                              {renderQuestionList(
                                secQuestions,
                                `${card.id}-s${si}`,
                                'var(--surface)'
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}

                    {/* Legacy pre-upgrade gaps block ONLY for older cards */}
                    {hasLegacyGaps && (
                      <div
                        className="space-y-1.5 rounded-[12px] px-3.5 py-2.5"
                        style={{ background: innerBg }}
                      >
                        <div
                          className="flex items-center gap-1.5 text-[11.5px] font-semibold"
                          style={{ color: 'var(--selected-ink)' }}
                        >
                          <ShieldCheck size={12} />
                          <span>把关提醒</span>
                        </div>
                        <ul
                          className="m-0 list-none space-y-1 p-0 text-[12.5px] leading-[1.65]"
                          style={{ color: 'var(--ink-body)' }}
                        >
                          {card.gaps_and_advice!.map((g, gi) => (
                            <li key={gi} className="flex items-start gap-1.5">
                              <span className="shrink-0 opacity-60">•</span>
                              <span>
                                <RichInlineText text={g} onJumpTimeMs={jumpToTimeMs} />
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {/* Card-level questions (shown ONLY for older cards or explicit cross-topic questions) */}
                    {hasCardQuestions && (
                      <div className="space-y-2">
                        {renderQuestionList(card.questions, `${card.id}-root`, innerBg)}
                      </div>
                    )}

                    {/* Legacy v1 fallback ONLY for old pre-upgrade cards */}
                    {!card.is_v2 && card.perspective_zh && (
                      <div
                        className="pt-2.5 text-[12.5px] leading-[1.68]"
                        style={{
                          color: 'var(--ink-secondary)',
                          borderTop: '1px solid var(--divider)',
                        }}
                      >
                        {card.perspective_zh}
                      </div>
                    )}
                  </article>
                );
              })
            )}
          </div>
        )}

        {/* TAB 2: Noise-Filtered Topic-Clustered Meeting Memory */}
        {advisorTab === 'digest' && (
          <div className="space-y-3">
            {!latestDigest ? (
              <div
                className="rounded-[16px] p-7 text-center"
                style={{ background: 'var(--surface)' }}
              >
                <p className="text-[14px] font-medium" style={{ color: 'var(--ink-primary)' }}>
                  暂无会议脉络
                </p>
                <p className="mt-1.5 text-[12.5px] leading-relaxed" style={{ color: 'var(--ink-muted)' }}>
                  会议中每 {digestIntervalMin} 分钟自动过滤闲聊并沉淀按议题聚类的层次 Memory
                  <br />
                  也可随时点右上角立即刷新
                </p>
              </div>
            ) : (
              (() => {
                const isTree =
                  Boolean(latestDigest.is_memory_tree) ||
                  latestDigest.key_points.some((kp) => Array.isArray(kp.nodes) && kp.nodes.length > 0);
                const anchors = isTree
                  ? latestDigest.anchors && latestDigest.anchors.length > 0
                    ? latestDigest.anchors
                    : latestDigest.consensus
                  : [];

                return (
                  <div className="space-y-3">
                    {/* Global Status Card */}
                    <div className="rounded-[16px] p-4" style={{ background: 'var(--surface)' }}>
                      <div
                        className="flex items-center justify-between text-[11px]"
                        style={{ color: 'var(--ink-muted)' }}
                      >
                        <span>全局态势 · Memory</span>
                        <span className="font-mono-meta">
                          {latestDigest.covered_end_ms !== undefined && latestDigest.covered_end_ms !== null
                            ? `已读至 ${formatRecTime(latestDigest.covered_end_ms)} · `
                            : ''}
                          v{latestDigest.version}
                        </span>
                      </div>
                      <p
                        className="mt-1.5 mb-0 text-[14.5px] font-semibold leading-[1.52]"
                        style={{ color: 'var(--ink-primary)' }}
                      >
                        <RichInlineText
                          text={latestDigest.current_topic}
                          onJumpTimeMs={jumpToTimeMs}
                        />
                      </p>
                    </div>

                    {/* Independent Topic Blocks */}
                    {latestDigest.key_points.length > 0 && (
                      <div className="space-y-2.5">
                        {latestDigest.key_points.map((kp, i) => {
                          const isStructured = Boolean(kp.title);
                          const hasNodes = Array.isArray(kp.nodes) && kp.nodes.length > 0;
                          const statusMeta = kp.status ? TOPIC_STATUS_META[kp.status] : null;
                          const num = kp.topic_index || i + 1;
                          const topicJumpMs = resolveSectionJumpMs(kp.start_ms, kp.stage);

                          return (
                            <div
                              key={kp.id || i}
                              className="space-y-2.5 rounded-[16px] p-4"
                              style={{ background: 'var(--surface)' }}
                            >
                              {isStructured ? (
                                <>
                                  <div className="flex items-start justify-between gap-2">
                                    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                                      <span
                                        className="font-mono-meta shrink-0 rounded-[6px] px-1.5 py-0.5 text-[10.5px] font-semibold"
                                        style={{
                                          background: 'var(--cta-bg)',
                                          color: 'var(--cta-ink)',
                                        }}
                                      >
                                        {String(num).padStart(2, '0')}
                                      </span>
                                      <h4
                                        className="m-0 text-[14px] font-semibold leading-snug"
                                        style={{ color: 'var(--ink-primary)' }}
                                      >
                                        {kp.title}
                                      </h4>
                                      {statusMeta && (
                                        <span
                                          className="shrink-0 rounded-[5px] px-1.5 py-[1px] text-[10px] font-medium"
                                          style={{
                                            background: statusMeta.bg,
                                            color: statusMeta.fg,
                                          }}
                                        >
                                          {statusMeta.label}
                                        </span>
                                      )}
                                    </div>

                                    {kp.stage && (
                                      <button
                                        type="button"
                                        onClick={() => jumpToTimeMs(topicJumpMs)}
                                        title="点击跳到左侧该议题起始录音位置"
                                        className="tactile font-mono-meta shrink-0 rounded-[7px] px-2 py-0.5 text-[10.5px]"
                                        style={{
                                          background: 'var(--bg-canvas)',
                                          color: 'var(--selected-ink)',
                                        }}
                                      >
                                        {kp.stage}
                                      </button>
                                    )}
                                  </div>

                                  {kp.summary && (
                                    <p
                                      className="m-0 text-[12.5px] leading-[1.68]"
                                      style={{ color: 'var(--ink-secondary)' }}
                                    >
                                      <RichInlineText
                                        text={kp.summary}
                                        onJumpTimeMs={jumpToTimeMs}
                                      />
                                    </p>
                                  )}

                                  {hasNodes ? (
                                    <div
                                      className="space-y-2 rounded-[12px] p-3"
                                      style={{ background: 'var(--bg-canvas)' }}
                                    >
                                      {kp.nodes!.map((nd, ni) => {
                                        const tagMeta =
                                          nd.tag && nd.tag in NODE_TAG_META
                                            ? NODE_TAG_META[nd.tag as keyof typeof NODE_TAG_META]
                                            : null;
                                        return (
                                          <div key={ni} className="space-y-1">
                                            <div
                                              className="flex items-start gap-2 text-[13px] leading-[1.64]"
                                              style={{ color: 'var(--ink-primary)' }}
                                            >
                                              {tagMeta ? (
                                                <span
                                                  className="mt-[3px] shrink-0 rounded-[5px] px-1.5 py-[1px] text-[10px] font-semibold"
                                                  style={{
                                                    background: tagMeta.bg,
                                                    color: tagMeta.fg,
                                                  }}
                                                >
                                                  {tagMeta.label}
                                                </span>
                                              ) : (
                                                <span
                                                  className="mt-[8px] h-[5px] w-[5px] shrink-0 rounded-full"
                                                  style={{
                                                    background: 'var(--selected-badge)',
                                                    opacity: 0.65,
                                                  }}
                                                />
                                              )}
                                              <span className="font-medium">
                                                <RichInlineText
                                                  text={nd.point}
                                                  onJumpTimeMs={jumpToTimeMs}
                                                />
                                              </span>
                                            </div>
                                            {nd.details && nd.details.length > 0 && (
                                              <ul
                                                className="m-0 ml-[14px] list-none space-y-1 pl-3 text-[12px] leading-[1.64]"
                                                style={{
                                                  borderLeft: '1.5px solid var(--divider)',
                                                  color: 'var(--ink-secondary)',
                                                }}
                                              >
                                                {nd.details.map((det, di) => (
                                                  <li key={di}>
                                                    <RichInlineText
                                                      text={det}
                                                      onJumpTimeMs={jumpToTimeMs}
                                                    />
                                                  </li>
                                                ))}
                                              </ul>
                                            )}
                                          </div>
                                        );
                                      })}
                                    </div>
                                  ) : kp.points && kp.points.length > 0 ? (
                                    <ul
                                      className="m-0 list-none space-y-1 p-0 text-[12.5px] leading-[1.68]"
                                      style={{ color: 'var(--ink-secondary)' }}
                                    >
                                      {kp.points.map((pt, pi) => (
                                        <li key={pi} className="flex items-start gap-1.5">
                                          <span className="mt-[2px] shrink-0 opacity-50">·</span>
                                          <span>{pt}</span>
                                        </li>
                                      ))}
                                    </ul>
                                  ) : null}
                                </>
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

                    {/* Compact Hard Anchors Block */}
                    {isTree && anchors.length > 0 && (
                      <div
                        className="space-y-1.5 rounded-[14px] p-3.5"
                        style={{ background: 'var(--surface)' }}
                      >
                        <div
                          className="text-[11px] font-semibold tracking-wide"
                          style={{ color: 'var(--ink-muted)' }}
                        >
                          硬指标与关键锚点
                        </div>
                        <ul
                          className="m-0 list-none space-y-1.5 p-0 text-[12.5px] leading-[1.6]"
                          style={{ color: 'var(--ink-body)' }}
                        >
                          {anchors.map((a, i) => (
                            <li key={i} className="flex items-start gap-2">
                              <span
                                className="mt-[7px] h-[5px] w-[5px] shrink-0 rounded-full"
                                style={{ background: 'var(--missed-badge)' }}
                              />
                              <span>
                                <RichInlineText text={a} onJumpTimeMs={jumpToTimeMs} />
                              </span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}

                    {/* Legacy compatibility for older meetings */}
                    {!isTree && (latestDigest.consensus.length > 0 || latestDigest.open_questions.length > 0) && (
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
                  </div>
                );
              })()
            )}
          </div>
        )}

        {/* TAB 3: Final Post-Meeting Report & ZIP Export */}
        {advisorTab === 'review' && (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-1.5">
              {reviewBusy ? (
                <button
                  onClick={handleStopReview}
                  className="tactile inline-flex h-8.5 items-center gap-1.5 rounded-[10px] px-3 text-[12.5px] font-medium"
                  style={{ background: 'var(--wrong-fill)', color: 'var(--wrong-ink)' }}
                >
                  <Square size={11} className="fill-current" />
                  <span>停止生成</span>
                </button>
              ) : (
                <button
                  onClick={handleGenerateReview}
                  className="tactile btn-cta inline-flex h-8.5 items-center gap-1.5 rounded-[10px] px-3 text-[12.5px] font-medium"
                >
                  <Sparkles size={13} />
                  <span>{meeting.review_markdown ? '重新生成' : '生成报告'}</span>
                </button>
              )}

              <button
                disabled={archiveBusy || reviewBusy}
                onClick={handleDownloadArchive}
                title="一键打包：本份终极复盘报告 (01) + 双语实录 (02) + 会议信息与术语 (03) + 完整录音 MP3 (04) + 背景附件与截图 (05) + 备份 JSON (06)"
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
                  <span>{reviewThinking ? '最高强度深度思考中…' : '正在整理终极复盘报告…'}</span>
                </div>
                {reviewThinking && (
                  <p className="m-0 text-[11.5px] leading-relaxed opacity-75">
                    {tailSnippet(reviewThinking, 96)}
                  </p>
                )}
              </div>
            )}

            {streamingReview || interruptedReview || meeting.review_markdown ? (
              <div
                className="space-y-2 rounded-[16px] p-4"
                style={{
                  background: streamingReview ? 'var(--selected-fill)' : 'var(--surface)',
                }}
              >
                {interruptedReview && !streamingReview && (
                  <div
                    className="flex items-center justify-between rounded-[10px] px-3 py-1.5 text-[11.5px]"
                    style={{ background: 'var(--missed-fill)', color: 'var(--missed-ink)' }}
                  >
                    <span>以下为中断前已生成的草稿（未覆盖原存档）</span>
                    <button
                      onClick={() => handleCopyText('interrupted-review', interruptedReview)}
                      className="tactile bg-transparent font-medium underline"
                      style={{ color: 'var(--missed-ink)' }}
                    >
                      {copiedKey === 'interrupted-review' ? '已复制' : '复制草稿'}
                    </button>
                  </div>
                )}
                <MarkdownBlock
                  content={streamingReview || interruptedReview || meeting.review_markdown}
                  onJumpTimeMs={jumpToTimeMs}
                />
              </div>
            ) : !reviewBusy ? (
              <div
                className="rounded-[16px] p-7 text-center text-[13px] leading-relaxed"
                style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
              >
                整合全场实录、背景文档、脉络、参谋与对话，
                <br />
                生成清晰好读的结构化会议复盘笔记（同步写入 ZIP）
              </div>
            ) : null}
          </div>
        )}
      </div>
    </section>
  );
};
