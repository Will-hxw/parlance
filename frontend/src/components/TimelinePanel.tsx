import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { useShallow } from 'zustand/react/shallow';
import {
  ArrowDown,
  Check,
  Copy,
  FileAudio,
  Headphones,
  Loader2,
  MessageSquarePlus,
  RotateCcw,
  Search,
  Sparkles,
  Star,
  Volume2,
} from 'lucide-react';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import type { Speaker, SpeakerRole, Utterance } from '../types/meeting';
import { SelectPicker } from './SelectPicker';

const ROLE_LABELS: Record<SpeakerRole, string> = {
  expert: '专家',
  self: '我方',
  team: '团队',
  other: '参会',
};

function formatTimeMs(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) {
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function speakerBadgeStyle(colorToken: string): React.CSSProperties {
  const valid = ['terracotta', 'slate', 'sage', 'ochre', 'plum', 'teal'];
  const key = valid.includes(colorToken) ? colorToken : 'slate';
  return {
    background: `var(--spk-${key}-bg)`,
    color: `var(--spk-${key}-fg)`,
  };
}

export const TimelinePanel: React.FC = () => {
  const {
    meeting,
    speakers,
    utterances,
    drafts,
    settings,
    highlightedUtteranceId,
    highlightNonce,
    upsertSpeaker,
    upsertUtterance,
    applySnapshot,
    prependAdvisorCard,
    setAdvisorBusy,
    setQuotedUtteranceId,
    setAdvisorTab,
    pushToast,
  } = useMeetingStore(
    useShallow((s) => ({
      meeting: s.meeting,
      speakers: s.speakers,
      utterances: s.utterances,
      drafts: s.drafts,
      settings: s.settings,
      highlightedUtteranceId: s.highlightedUtteranceId,
      highlightNonce: s.highlightNonce,
      upsertSpeaker: s.upsertSpeaker,
      upsertUtterance: s.upsertUtterance,
      applySnapshot: s.applySnapshot,
      prependAdvisorCard: s.prependAdvisorCard,
      setAdvisorBusy: s.setAdvisorBusy,
      setQuotedUtteranceId: s.setQuotedUtteranceId,
      setAdvisorTab: s.setAdvisorTab,
      pushToast: s.pushToast,
    }))
  );

  const [searchText, setSearchText] = useState('');
  const [filterSpeakerId, setFilterSpeakerId] = useState('');
  const [starredOnly, setStarredOnly] = useState(false);

  const [editingSpeaker, setEditingSpeaker] = useState<{
    speaker: Speaker;
    utteranceId: string;
    name: string;
    role: SpeakerRole;
  } | null>(null);

  const [editingUtt, setEditingUtt] = useState<{
    id: string;
    corrected_text: string;
    semantic_translation: string;
  } | null>(null);

  const [inspectUttId, setInspectUttId] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [playingAudioId, setPlayingAudioId] = useState<string | null>(null);
  const [playbackRate, setPlaybackRate] = useState<1 | 1.25 | 1.5>(1);
  const [importBusy, setImportBusy] = useState(false);
  const [pendingOps, setPendingOps] = useState<Record<string, boolean>>({});
  const [justRefinedIds, setJustRefinedIds] = useState<Record<string, boolean>>({});

  const scrollRef = useRef<HTMLDivElement>(null);
  const audioElRef = useRef<HTMLAudioElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [autoFollow, setAutoFollow] = useState(true);
  const [unreadCount, setUnreadCount] = useState(0);
  const prevCountRef = useRef(0);
  const prevStatusMapRef = useRef<Record<string, string>>({});
  const programmaticScrollUntilRef = useRef(0);
  const lastHighlightNonceRef = useRef(0);

  const stopAudio = useCallback(() => {
    const cur = audioElRef.current;
    audioElRef.current = null;
    if (cur) {
      cur.onended = null;
      cur.onerror = null;
      try {
        cur.pause();
        cur.removeAttribute('src');
        cur.load();
      } catch {
        // ignore
      }
    }
    setPlayingAudioId(null);
  }, []);

  useEffect(() => {
    return () => {
      stopAudio();
    };
  }, [stopAudio]);

  useEffect(() => {
    if (!editingSpeaker) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setEditingSpeaker(null);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [editingSpeaker]);

  // Animate only utterances that JUST transitioned into 'refined' (avoid re-animating on virtual scroll)
  useEffect(() => {
    const newlyRefined: string[] = [];
    const nextMap: Record<string, string> = {};
    for (const u of utterances) {
      nextMap[u.id] = u.status;
      const prevSt = prevStatusMapRef.current[u.id];
      if (prevSt && prevSt !== 'refined' && u.status === 'refined') {
        newlyRefined.push(u.id);
      }
    }
    prevStatusMapRef.current = nextMap;
    if (newlyRefined.length > 0) {
      setJustRefinedIds((prev) => {
        const next = { ...prev };
        for (const id of newlyRefined) next[id] = true;
        return next;
      });
      window.setTimeout(() => {
        setJustRefinedIds((prev) => {
          const next = { ...prev };
          for (const id of newlyRefined) delete next[id];
          return next;
        });
      }, 360);
    }
  }, [utterances]);

  const speakerMap = useMemo(() => {
    const map: Record<string, Speaker> = {};
    for (const s of speakers) map[s.id] = s;
    return map;
  }, [speakers]);

  const filteredUtterances = useMemo(() => {
    const q = searchText.trim().toLowerCase();
    return utterances.filter((u) => {
      if (filterSpeakerId && u.speaker_id !== filterSpeakerId) return false;
      if (starredOnly && !u.is_starred) return false;
      if (q) {
        const hay = `${u.corrected_text} ${u.raw_asr_text} ${u.semantic_translation}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [utterances, filterSpeakerId, starredOnly, searchText]);

  const draftList = useMemo(
    () => Object.values(drafts).filter((d) => d.raw_text.trim().length > 0),
    [drafts]
  );
  const timelineOrder = settings?.pipeline.timeline_order || 'original_first';

  const virtualizer = useVirtualizer({
    count: filteredUtterances.length,
    getScrollElement: () => scrollRef.current,
    getItemKey: (index) => filteredUtterances[index]?.id ?? index,
    estimateSize: () => 122,
    overscan: 8,
  });

  useEffect(() => {
    if (!highlightedUtteranceId) {
      return;
    }
    if (lastHighlightNonceRef.current === highlightNonce) return;
    const idx = filteredUtterances.findIndex((u) => u.id === highlightedUtteranceId);
    if (idx < 0 && (searchText || filterSpeakerId || starredOnly)) {
      setSearchText('');
      setFilterSpeakerId('');
      setStarredOnly(false);
      return;
    }
    if (idx >= 0) {
      lastHighlightNonceRef.current = highlightNonce;
      setAutoFollow(false);
      programmaticScrollUntilRef.current = Date.now() + 800;
      virtualizer.scrollToIndex(idx, { align: 'center', behavior: 'auto' });
      // Re-align after two frames once dynamic virtual item heights are measured to eliminate jump drift
      requestAnimationFrame(() => {
        requestAnimationFrame(() => {
          programmaticScrollUntilRef.current = Date.now() + 450;
          virtualizer.scrollToIndex(idx, { align: 'center', behavior: 'auto' });
        });
      });
    }
  }, [highlightedUtteranceId, highlightNonce, filteredUtterances, searchText, filterSpeakerId, starredOnly, virtualizer]);

  const draftSignature = useMemo(
    () => draftList.map((d) => `${d.channel}:${d.raw_text.length}:${(d.draft_translation || '').length}`).join('|'),
    [draftList]
  );

  useEffect(() => {
    const curCount = filteredUtterances.length;
    const added = Math.max(0, curCount - prevCountRef.current);
    prevCountRef.current = curCount;

    if (autoFollow && (added > 0 || draftList.length > 0)) {
      programmaticScrollUntilRef.current = Date.now() + 250;
      requestAnimationFrame(() => {
        if (scrollRef.current) {
          scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
        }
      });
    } else if (!autoFollow && added > 0) {
      setUnreadCount((c) => c + added);
    }
  }, [filteredUtterances.length, draftList.length, draftSignature, autoFollow]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    if (Date.now() < programmaticScrollUntilRef.current) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distanceFromBottom < 80) {
      if (!autoFollow) setAutoFollow(true);
      if (unreadCount > 0) setUnreadCount(0);
    } else if (autoFollow) {
      setAutoFollow(false);
    }
  };

  const scrollToBottom = () => {
    setAutoFollow(true);
    setUnreadCount(0);
    programmaticScrollUntilRef.current = Date.now() + 650;
    if (scrollRef.current) {
      scrollRef.current.scrollTo({ top: scrollRef.current.scrollHeight, behavior: 'smooth' });
    }
  };

  const runGuarded = async (opKey: string, fn: () => Promise<void>) => {
    if (pendingOps[opKey]) return;
    setPendingOps((p) => ({ ...p, [opKey]: true }));
    try {
      await fn();
    } finally {
      setPendingOps((p) => {
        const next = { ...p };
        delete next[opKey];
        return next;
      });
    }
  };

  const handleCopy = async (u: Utterance) => {
    const sp = speakerMap[u.speaker_id]?.display_name || 'Speaker';
    const text = `[${formatTimeMs(u.start_ms)}] ${sp}\n${u.corrected_text}\n${u.semantic_translation}`;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(u.id);
      window.setTimeout(() => setCopiedId((prev) => (prev === u.id ? null : prev)), 1400);
    } catch {
      pushToast('error', '复制失败');
    }
  };

  const handleStar = (u: Utterance) =>
    runGuarded(`star:${u.id}`, async () => {
      try {
        const res = await api.updateUtterance(u.id, { is_starred: !u.is_starred });
        upsertUtterance(res.utterance);
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handleRetryRefine = (u: Utterance) =>
    runGuarded(`retry:${u.id}`, async () => {
      try {
        const res = await api.retryRefine(u.id);
        if (res.utterance) upsertUtterance(res.utterance);
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handleRelisten = (u: Utterance) =>
    runGuarded(`relisten:${u.id}`, async () => {
      try {
        pushToast('info', '重听原声中...');
        const res = await api.relistenUtterance(u.id);
        upsertUtterance(res.utterance);
        pushToast('info', '原声复核完成');
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handlePlayAudio = (u: Utterance) => {
    const wasSame = playingAudioId === u.id;
    stopAudio();
    if (wasSame) return;

    const audio = new Audio(`/api/utterances/${u.id}/audio?t=${Date.now()}`);
    audio.playbackRate = playbackRate;
    let errored = false;
    audioElRef.current = audio;
    setPlayingAudioId(u.id);
    audio.onended = () => {
      if (audioElRef.current !== audio) return;
      stopAudio();
    };
    audio.onerror = () => {
      if (audioElRef.current !== audio) return;
      errored = true;
      stopAudio();
      pushToast('warning', '无本地录音片段');
    };
    audio.play().catch((err) => {
      if (audioElRef.current !== audio) return;
      stopAudio();
      if (!errored && (err as Error)?.name !== 'AbortError') {
        pushToast('warning', '音频播放失败，请重试');
      }
    });
  };

  const handleCyclePlaybackRate = (e: React.MouseEvent) => {
    e.stopPropagation();
    const next: 1 | 1.25 | 1.5 = playbackRate === 1 ? 1.25 : playbackRate === 1.25 ? 1.5 : 1;
    setPlaybackRate(next);
    if (audioElRef.current) {
      audioElRef.current.playbackRate = next;
    }
  };

  const handleAskAdvisor = (u: Utterance, mode: 'analyze' | 'question') =>
    runGuarded(`adv:${u.id}:${mode}`, async () => {
      if (!meeting) return;
      const targetMeetingId = meeting.id;
      if (useMeetingStore.getState().advisorBusyByMeeting[targetMeetingId]) {
        pushToast('info', '参谋正在分析中，请稍候…');
        return;
      }
      setAdvisorTab('advisor');
      setAdvisorBusy(targetMeetingId, true);
      const hint =
        mode === 'question'
          ? '请重点针对这条发言，结合全场上下文给出 2~3 个自然好念的地道 Easy 英文追问。'
          : '请深度拆解这条发言背后的逻辑链条、潜台词、漏洞风险，以及与前文或背景文档的矛盾点。';
      try {
        const res = await api.triggerAdvisor(targetMeetingId, {
          trigger_type: 'utterance_action',
          utterance_ids: [u.id],
          action_hint: hint,
        });
        if (res.card) prependAdvisorCard(res.card);
      } catch (err) {
        pushToast('error', (err as Error).message);
      } finally {
        setAdvisorBusy(targetMeetingId, false);
      }
    });

  const handleSaveSpeaker = () =>
    runGuarded('saveSpeaker', async () => {
      if (!editingSpeaker) return;
      const trimmed = editingSpeaker.name.trim();
      if (!trimmed) {
        pushToast('warning', '说话人名称不能为空');
        return;
      }
      try {
        const res = await api.updateSpeaker(editingSpeaker.speaker.id, {
          display_name: trimmed,
          role: editingSpeaker.role,
        });
        upsertSpeaker(res.speaker);
        setEditingSpeaker(null);
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handleReassignSpeaker = (utteranceId: string, newSpeakerId: string) =>
    runGuarded(`reassign:${utteranceId}`, async () => {
      try {
        const res = await api.updateUtterance(utteranceId, { speaker_id: newSpeakerId });
        upsertUtterance(res.utterance);
        setEditingSpeaker(null);
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handleMergeSpeaker = (sourceSpeakerId: string, targetSpeakerId: string) =>
    runGuarded(`merge:${sourceSpeakerId}`, async () => {
      const targetMeetingId = meeting?.id;
      const srcName = speakerMap[sourceSpeakerId]?.display_name || '该说话人';
      const tgtName = speakerMap[targetSpeakerId]?.display_name || '目标说话人';
      if (!window.confirm(`确认将本场所有「${srcName}」的发言合并到「${tgtName}」？（合并后不可撤销）`)) {
        return;
      }
      try {
        const res = await api.mergeSpeaker(sourceSpeakerId, targetSpeakerId);
        if (useMeetingStore.getState().activeMeetingId !== targetMeetingId) return;
        if (filterSpeakerId === sourceSpeakerId) {
          setFilterSpeakerId(targetSpeakerId);
        }
        if (res.snapshot) {
          applySnapshot(res.snapshot);
        }
        setEditingSpeaker(null);
        pushToast('info', '已合并整场说话人');
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handleSaveInlineEdit = () =>
    runGuarded('saveEdit', async () => {
      if (!editingUtt) return;
      try {
        const res = await api.updateUtterance(editingUtt.id, {
          corrected_text: editingUtt.corrected_text,
          semantic_translation: editingUtt.semantic_translation,
        });
        upsertUtterance(res.utterance);
        setEditingUtt(null);
      } catch (err) {
        pushToast('error', (err as Error).message);
      }
    });

  const handleImportAudio = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file || !meeting) return;
    const targetMeetingId = meeting.id;
    setImportBusy(true);
    try {
      const res = await api.importAudioFile(targetMeetingId, file);
      if (useMeetingStore.getState().activeMeetingId === targetMeetingId) {
        const snap = await api.getSnapshot(targetMeetingId).catch(() => null);
        if (snap && useMeetingStore.getState().activeMeetingId === targetMeetingId) {
          applySnapshot(snap);
        }
      }
      pushToast('info', `已导入 ${res.imported_utterances} 条，正在后台精译`);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setImportBusy(false);
    }
  };

  return (
    <section
      className="relative flex h-full flex-col overflow-hidden"
      style={{ background: 'var(--bg-canvas)' }}
    >
      {/* Ultra-clean filter bar */}
      <div className="flex h-14 shrink-0 items-center justify-between gap-2 px-4">
        <div className="flex min-w-0 flex-1 items-center gap-1.5">
          <div
            className="flex h-8 min-w-[84px] max-w-[168px] flex-1 items-center gap-1.5 rounded-[10px] px-2.5"
            style={{ background: 'var(--surface)' }}
          >
            <Search size={13} className="shrink-0" style={{ color: 'var(--ink-muted)' }} />
            <input
              value={searchText}
              onChange={(e) => setSearchText(e.target.value)}
              placeholder="搜索..."
              className="min-w-0 w-full bg-transparent text-[12px] outline-none"
              style={{ color: 'var(--ink-primary)' }}
            />
          </div>

          <SelectPicker
            size="sm"
            value={filterSpeakerId}
            onChange={setFilterSpeakerId}
            options={[
              { value: '', label: `全部 (${speakers.length})` },
              ...speakers.map((s) => ({ value: s.id, label: s.display_name })),
            ]}
            className="w-[104px] shrink-0"
            menuClassName="min-w-[144px]"
          />

          <button
            onClick={() => setStarredOnly((v) => !v)}
            className="tactile inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
            style={{
              background: starredOnly ? 'var(--missed-fill)' : 'var(--surface)',
              color: starredOnly ? 'var(--missed-ink)' : 'var(--ink-secondary)',
            }}
          >
            <Star size={12} className="shrink-0" fill={starredOnly ? 'currentColor' : 'none'} />
            <span>标星</span>
          </button>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <input
            ref={fileInputRef}
            type="file"
            accept=".wav,.mp3,.m4a,.webm,.ogg,.flac"
            className="hidden"
            onChange={handleImportAudio}
          />
          <button
            disabled={importBusy}
            onClick={() => fileInputRef.current?.click()}
            className="tactile btn-surface inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
          >
            {importBusy ? <Loader2 size={12} className="animate-spin" /> : <FileAudio size={12} />}
            <span>导入</span>
          </button>
        </div>
      </div>

      {/* Permanent Bilingual Virtualized Timeline */}
      <div
        ref={scrollRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto px-5 pb-5"
      >
        {filteredUtterances.length === 0 && draftList.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center text-center">
            {utterances.length > 0 ? (
              <p className="text-[13.5px]" style={{ color: 'var(--ink-muted)' }}>
                无匹配记录
              </p>
            ) : (
              <>
                <p
                  className="font-serif-title text-[20px] font-semibold"
                  style={{ color: 'var(--ink-primary)' }}
                >
                  双语时间线
                </p>
                <p className="mt-2 text-[13px]" style={{ color: 'var(--ink-muted)' }}>
                  点击顶栏「录音」实时转写，或导入本地音频
                </p>
                <button
                  disabled={importBusy}
                  onClick={() => fileInputRef.current?.click()}
                  className="tactile btn-surface mt-5 inline-flex h-9 items-center gap-1.5 rounded-[12px] px-4 text-[13px] font-medium"
                >
                  {importBusy ? <Loader2 size={13} className="animate-spin" /> : <FileAudio size={13} />}
                  <span>导入音频</span>
                </button>
              </>
            )}
          </div>
        ) : (
          <>
            <div
              style={{
                height: `${virtualizer.getTotalSize()}px`,
                width: '100%',
                position: 'relative',
              }}
            >
              {virtualizer.getVirtualItems().map((vItem) => {
                const u = filteredUtterances[vItem.index];
                const sp = speakerMap[u.speaker_id];
                const isEditing = editingUtt?.id === u.id;
                const isInspecting = inspectUttId === u.id;

                const origBlock = (
                  <p
                    onDoubleClick={() =>
                      setEditingUtt({
                        id: u.id,
                        corrected_text: u.corrected_text,
                        semantic_translation: u.semantic_translation,
                      })
                    }
                    className="break-words text-[13.5px] leading-[1.6]"
                    style={{ color: 'var(--ink-secondary)' }}
                  >
                    {u.corrected_text}
                  </p>
                );

                const transBlock = (
                  <div
                    onDoubleClick={() =>
                      setEditingUtt({
                        id: u.id,
                        corrected_text: u.corrected_text,
                        semantic_translation: u.semantic_translation,
                      })
                    }
                    className={`mt-1.5 ${justRefinedIds[u.id] ? 'refine-upgrade' : ''}`}
                  >
                    {u.status === 'refining' || u.status === 'queued' ? (
                      u.draft_translation ? (
                        <div className="space-y-1">
                          <p
                            className="text-[15px] leading-[1.68] font-medium opacity-85"
                            style={{ color: 'var(--ink-primary)' }}
                          >
                            {u.draft_translation}
                          </p>
                          <div className="flex items-center gap-1 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                            <Loader2 size={10} className="animate-spin" />
                            <span>顺句精译中…</span>
                          </div>
                        </div>
                      ) : (
                        <div className="flex items-center gap-1.5 text-[12.5px]" style={{ color: 'var(--ink-muted)' }}>
                          <Loader2 size={12} className="animate-spin" />
                          <span>翻译中...</span>
                        </div>
                      )
                    ) : u.status === 'relistening' ? (
                      <div className="flex items-center gap-1.5 text-[12.5px]" style={{ color: 'var(--correct-ink)' }}>
                        <Loader2 size={12} className="animate-spin" />
                        <span>原声复核中...</span>
                      </div>
                    ) : u.status === 'failed' ? (
                      <div className="flex items-center justify-between gap-2 text-[12.5px]">
                        <span style={{ color: 'var(--wrong-ink)' }}>
                          失败：{u.error_message || '超时'}
                        </span>
                        <button
                          onClick={() => handleRetryRefine(u)}
                          className="tactile btn-surface inline-flex items-center gap-1 rounded-[8px] px-2 py-1 text-[11.5px]"
                        >
                          <RotateCcw size={11} /> 重试
                        </button>
                      </div>
                    ) : (
                      <p
                        className="text-[15px] leading-[1.68] font-medium"
                        style={{ color: 'var(--ink-primary)' }}
                      >
                        {u.semantic_translation || u.draft_translation}
                      </p>
                    )}
                  </div>
                );

                return (
                  <div
                    key={u.id}
                    data-index={vItem.index}
                    ref={virtualizer.measureElement}
                    style={{
                      position: 'absolute',
                      top: 0,
                      left: 0,
                      width: '100%',
                      transform: `translateY(${vItem.start}px)`,
                      paddingBottom: '10px',
                    }}
                  >
                    <article
                      className="group relative overflow-hidden rounded-[16px] px-4 py-3.5 transition-all duration-300"
                      style={{
                        background:
                          highlightedUtteranceId === u.id
                            ? 'var(--selected-fill)'
                            : u.is_starred
                              ? 'var(--missed-fill)'
                              : 'var(--surface)',
                        boxShadow:
                          highlightedUtteranceId === u.id
                            ? 'inset 0 0 0 1.5px var(--selected-badge)'
                            : 'none',
                      }}
                    >
                      {/* Meta row */}
                      <div className="mb-1.5 flex items-center gap-1.5 pr-2">
                        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                          <span className="font-mono-meta shrink-0 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                            {formatTimeMs(u.start_ms)}
                          </span>

                          {sp && (
                            <button
                              onClick={() =>
                                setEditingSpeaker({
                                  speaker: sp,
                                  utteranceId: u.id,
                                  name: sp.display_name,
                                  role: sp.role,
                                })
                              }
                              className="tactile max-w-[112px] truncate rounded-[6px] px-1.5 py-[1px] text-[10.5px] font-bold leading-[1.45]"
                              style={speakerBadgeStyle(sp.color_token)}
                            >
                              {sp.display_name}
                            </button>
                          )}

                          {u.has_correction && (
                            <button
                              onClick={() => setInspectUttId(isInspecting ? null : u.id)}
                              className="tactile shrink-0 rounded-[7px] px-1.5 py-0.5 text-[10.5px] font-medium"
                              style={{
                                background: 'var(--missed-fill)',
                                color: 'var(--missed-ink)',
                              }}
                            >
                              已纠偏
                            </button>
                          )}

                          {u.audio_verified && (
                            <button
                              onClick={() => setInspectUttId(isInspecting ? null : u.id)}
                              className="tactile shrink-0 rounded-[7px] px-1.5 py-0.5 text-[10.5px] font-medium"
                              style={{
                                background: 'var(--correct-fill)',
                                color: 'var(--correct-ink)',
                              }}
                            >
                              原声核验
                            </button>
                          )}
                        </div>
                      </div>

                      {/* Floating frosted hover action bar (never collides with bottom playback controls) */}
                      <div
                        className="shadow-nav-pill pointer-events-none absolute right-2.5 top-2 z-10 flex items-center gap-0.5 whitespace-nowrap rounded-[10px] px-1 py-0.5 opacity-0 backdrop-blur-md transition duration-150 group-hover:pointer-events-auto group-hover:opacity-100"
                        style={{ background: 'var(--bg-canvas-header)' }}
                      >
                        <button
                          onClick={() => handlePlayAudio(u)}
                          title={playingAudioId === u.id ? '停止播放' : '播放原声'}
                          className="tactile shrink-0 rounded-[7px] bg-transparent p-1.5 hover:bg-[var(--surface)]"
                          style={{
                            color:
                              playingAudioId === u.id
                                ? 'var(--selected-ink)'
                                : 'var(--ink-muted)',
                          }}
                        >
                          <Volume2 size={13} />
                        </button>
                        <button
                          onClick={() => handleRelisten(u)}
                          title="重听原声"
                          className="tactile inline-flex shrink-0 items-center gap-1 rounded-[7px] bg-transparent px-2 py-1 text-[11.5px] font-medium hover:bg-[var(--surface)]"
                          style={{ color: 'var(--correct-ink)' }}
                        >
                          <Headphones size={12} className="shrink-0" />
                          <span>重听</span>
                        </button>
                        <button
                          onClick={() => handleAskAdvisor(u, 'analyze')}
                          className="tactile shrink-0 rounded-[7px] bg-transparent px-2 py-1 text-[11.5px] font-medium hover:bg-[var(--surface)]"
                          style={{ color: 'var(--ink-secondary)' }}
                        >
                          拆解
                        </button>
                        <button
                          onClick={() => handleAskAdvisor(u, 'question')}
                          className="tactile shrink-0 rounded-[7px] bg-transparent px-2 py-1 text-[11.5px] font-medium hover:bg-[var(--surface)]"
                          style={{ color: 'var(--selected-ink)' }}
                        >
                          追问
                        </button>
                        <button
                          onClick={() => setQuotedUtteranceId(u.id)}
                          title="引用"
                          className="tactile shrink-0 rounded-[7px] bg-transparent p-1.5 hover:bg-[var(--surface)]"
                          style={{ color: 'var(--ink-muted)' }}
                        >
                          <MessageSquarePlus size={13} />
                        </button>
                        <button
                          onClick={() => handleStar(u)}
                          title="标星"
                          className="tactile shrink-0 rounded-[7px] bg-transparent p-1.5 hover:bg-[var(--surface)]"
                          style={{
                            color: u.is_starred ? 'var(--missed-badge)' : 'var(--ink-muted)',
                          }}
                        >
                          <Star size={13} fill={u.is_starred ? 'currentColor' : 'none'} />
                        </button>
                        <button
                          onClick={() => handleCopy(u)}
                          title="复制"
                          className="tactile shrink-0 rounded-[7px] bg-transparent p-1.5 hover:bg-[var(--surface)]"
                          style={{ color: 'var(--ink-muted)' }}
                        >
                          {copiedId === u.id ? (
                            <Check size={13} style={{ color: 'var(--correct-badge)' }} />
                          ) : (
                            <Copy size={13} />
                          )}
                        </button>
                      </div>

                      {isInspecting && (
                        <div
                          className="mb-2.5 rounded-[12px] px-3 py-2 text-[12px]"
                          style={{ background: 'var(--bg-canvas)' }}
                        >
                          <div style={{ color: 'var(--ink-muted)' }}>
                            原识别：<span style={{ color: 'var(--ink-secondary)' }}>{u.raw_asr_text}</span>
                          </div>
                          {u.correction_reason && (
                            <div className="mt-1" style={{ color: 'var(--missed-ink)' }}>
                              {u.correction_reason}
                            </div>
                          )}
                          {u.audio_note && (
                            <div className="mt-1" style={{ color: 'var(--correct-ink)' }}>
                              {u.audio_note}
                            </div>
                          )}
                        </div>
                      )}

                      {isEditing ? (
                        <div className="space-y-2">
                          <textarea
                            rows={2}
                            value={editingUtt.corrected_text}
                            onChange={(e) =>
                              setEditingUtt({ ...editingUtt, corrected_text: e.target.value })
                            }
                            className="input-flat p-2.5 text-[13px]"
                            style={{ background: 'var(--bg-canvas)' }}
                          />
                          <textarea
                            rows={2}
                            value={editingUtt.semantic_translation}
                            onChange={(e) =>
                              setEditingUtt({
                                ...editingUtt,
                                semantic_translation: e.target.value,
                              })
                            }
                            className="input-flat p-2.5 text-[14px]"
                            style={{ background: 'var(--bg-canvas)' }}
                          />
                          <div className="flex justify-end gap-1.5">
                            <button
                              onClick={() => setEditingUtt(null)}
                              className="tactile btn-surface rounded-[10px] px-3 py-1 text-[12px]"
                            >
                              取消
                            </button>
                            <button
                              onClick={handleSaveInlineEdit}
                              className="tactile btn-cta rounded-[10px] px-3 py-1 text-[12px] font-medium"
                            >
                              保存
                            </button>
                          </div>
                        </div>
                      ) : timelineOrder === 'translation_first' ? (
                        <>
                          {transBlock}
                          <div className="mt-1.5">{origBlock}</div>
                        </>
                      ) : (
                        <>
                          {origBlock}
                          {transBlock}
                        </>
                      )}

                      {playingAudioId === u.id && (
                        <div className="mt-2.5 flex items-center justify-between border-t pt-2" style={{ borderColor: 'var(--hairline)' }}>
                          <div
                            className="inline-flex items-center gap-1.5 rounded-[8px] px-2 py-0.5 text-[11px] font-medium"
                            style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
                          >
                            <Volume2 size={11} className="animate-pulse" />
                            <span>正在播放原声</span>
                          </div>
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              onClick={handleCyclePlaybackRate}
                              title="切换播放倍速"
                              className="tactile font-mono-meta rounded-[7px] px-2 py-0.5 text-[11px] font-medium"
                              style={{ background: 'var(--bg-canvas)', color: 'var(--ink-secondary)' }}
                            >
                              {playbackRate}x
                            </button>
                            <button
                              type="button"
                              onClick={() => stopAudio()}
                              title="停止播放"
                              className="tactile rounded-[7px] px-2 py-0.5 text-[11px] font-medium"
                              style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
                            >
                              停止
                            </button>
                          </div>
                        </div>
                      )}
                    </article>
                  </div>
                );
              })}
            </div>

            {draftList.map((d) => {
              const sp = d.speaker_id ? speakerMap[d.speaker_id] : undefined;
              const fallbackName =
                d.channel === 'mic'
                  ? meeting?.audio_mode === 'dual'
                    ? '我'
                    : '发言中'
                  : '远端';
              return (
                <div
                  key={`draft-${d.channel}`}
                  className="mb-3 rounded-[16px] px-4 py-3"
                  style={{ background: 'var(--selected-fill)' }}
                >
                  <div className="mb-1 flex items-center gap-1.5 text-[10.5px] font-bold" style={{ color: 'var(--selected-ink)' }}>
                    <span className="recording-dot h-1.5 w-1.5 rounded-full" style={{ background: 'var(--selected-badge)' }} />
                    <span>{sp ? sp.display_name : fallbackName}</span>
                  </div>
                  <p className="break-words text-[13.5px] leading-[1.6]" style={{ color: 'var(--ink-secondary)' }}>
                    {d.raw_text}
                  </p>
                  {d.draft_translation && (
                    <p
                      className="mt-1.5 break-words text-[14.5px] font-medium leading-[1.65]"
                      style={{ color: 'var(--ink-primary)' }}
                    >
                      {d.draft_translation}
                    </p>
                  )}
                </div>
              );
            })}
          </>
        )}
      </div>

      {/* Minimalist Back-to-latest pill */}
      {!autoFollow && (
        <button
          onClick={scrollToBottom}
          className="tactile btn-cta shadow-desktop absolute bottom-4 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full px-3.5 py-1.5 text-[12px] font-medium"
        >
          <ArrowDown size={13} />
          <span>回到底部{unreadCount > 0 ? ` (${unreadCount})` : ''}</span>
        </button>
      )}

      {/* Speaker Rename Dialog */}
      {editingSpeaker && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: 'var(--scrim)', backdropFilter: 'blur(3px)' }}
          onClick={() => setEditingSpeaker(null)}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="animate-popover shadow-desktop w-full max-w-xs rounded-[24px] p-5"
            style={{ background: 'var(--bg-canvas)' }}
          >
            <h3 className="mb-3.5 text-[15px] font-semibold">说话人</h3>

            <div className="space-y-3">
              <input
                autoFocus
                value={editingSpeaker.name}
                onChange={(e) =>
                  setEditingSpeaker({ ...editingSpeaker, name: e.target.value })
                }
                onKeyDown={(e) => {
                  if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                  if (e.key === 'Enter') handleSaveSpeaker();
                }}
                placeholder="输入名称"
                className="input-flat h-10 px-3.5 text-[14px]"
              />

              <div className="grid grid-cols-4 gap-1.5">
                {(['expert', 'self', 'team', 'other'] as SpeakerRole[]).map((role) => (
                  <button
                    key={role}
                    onClick={() => setEditingSpeaker({ ...editingSpeaker, role })}
                    className="tactile rounded-[10px] py-1.5 text-[12px] font-medium"
                    style={{
                      background:
                        editingSpeaker.role === role
                          ? 'var(--selected-fill)'
                          : 'var(--surface)',
                      color:
                        editingSpeaker.role === role
                          ? 'var(--selected-ink)'
                          : 'var(--ink-secondary)',
                    }}
                  >
                    {ROLE_LABELS[role]}
                  </button>
                ))}
              </div>

              {speakers.length > 1 && (
                <div className="space-y-2.5 pt-2">
                  <div>
                    <div className="mb-1.5 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                      仅改派本句
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {speakers
                        .filter((s) => s.id !== editingSpeaker.speaker.id)
                        .map((s) => (
                          <button
                            key={s.id}
                            onClick={() =>
                              handleReassignSpeaker(editingSpeaker.utteranceId, s.id)
                            }
                            className="tactile btn-surface rounded-[8px] px-2.5 py-1 text-[11.5px]"
                          >
                            {s.display_name}
                          </button>
                        ))}
                    </div>
                  </div>

                  <div>
                    <div className="mb-1.5 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                      整场合并到（消除重复说话人）
                    </div>
                    <div className="flex flex-wrap gap-1.5">
                      {speakers
                        .filter((s) => s.id !== editingSpeaker.speaker.id)
                        .map((s) => (
                          <button
                            key={`merge-${s.id}`}
                            onClick={() =>
                              handleMergeSpeaker(editingSpeaker.speaker.id, s.id)
                            }
                            className="tactile rounded-[8px] px-2.5 py-1 text-[11.5px] font-medium"
                            style={{
                              background: 'var(--selected-fill)',
                              color: 'var(--selected-ink)',
                            }}
                          >
                            合并至 {s.display_name}
                          </button>
                        ))}
                    </div>
                  </div>
                </div>
              )}
            </div>

            <div className="mt-5 flex justify-end gap-2">
              <button
                onClick={() => setEditingSpeaker(null)}
                className="tactile btn-surface h-9 rounded-[11px] px-3.5 text-[12.5px] font-medium"
              >
                取消
              </button>
              <button
                onClick={handleSaveSpeaker}
                className="tactile btn-cta h-9 rounded-[11px] px-4 text-[12.5px] font-medium"
              >
                保存
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
};
