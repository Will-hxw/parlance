import React, { useEffect, useRef, useState } from 'react';
import {
  Check,
  ClipboardPaste,
  Copy,
  FileText,
  Image as ImageIcon,
  Loader2,
  Plus,
  Sparkles,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';

function extractUploadUrl(filePath?: string): string {
  if (!filePath) return '';
  const norm = filePath.replace(/\\/g, '/');
  const marker = '/uploads/';
  const idx = norm.lastIndexOf(marker);
  if (idx >= 0) return `/api/uploads/${norm.slice(idx + marker.length)}`;
  return '';
}

export const ContextDrawer: React.FC = () => {
  const {
    meeting,
    docs,
    glossary,
    setMeeting,
    setDocs,
    setGlossary,
    toggleContextDrawer,
    pushToast,
  } = useMeetingStore(
    useShallow((s) => ({
      meeting: s.meeting,
      docs: s.docs,
      glossary: s.glossary,
      setMeeting: s.setMeeting,
      setDocs: s.setDocs,
      setGlossary: s.setGlossary,
      toggleContextDrawer: s.toggleContextDrawer,
      pushToast: s.pushToast,
    }))
  );

  const [topic, setTopic] = useState('');
  const [domain, setDomain] = useState('');
  const [goal, setGoal] = useState('');
  const [userStance, setUserStance] = useState('');
  const [bgSummary, setBgSummary] = useState('');
  const [savingMeta, setSavingMeta] = useState(false);

  const [uploading, setUploading] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [applyingExtracted, setApplyingExtracted] = useState(false);
  const [addingTerm, setAddingTerm] = useState(false);
  const [extractedDraft, setExtractedDraft] = useState<{
    background_summary: string;
    domain: string;
    glossary: { source_term: string; target_term: string; note: string; checked: boolean }[];
  } | null>(null);

  const [newSrc, setNewSrc] = useState('');
  const [newTgt, setNewTgt] = useState('');
  const [newNote, setNewNote] = useState('');
  const [batchMode, setBatchMode] = useState(false);
  const [batchLines, setBatchLines] = useState('');
  const [copiedJson, setCopiedJson] = useState(false);
  const [showPasteJson, setShowPasteJson] = useState(false);
  const [pasteJsonText, setPasteJsonText] = useState('');
  const [importingJson, setImportingJson] = useState(false);

  const fileRef = useRef<HTMLInputElement>(null);
  const syncedMeetingRef = useRef<string | null>(null);

  useEffect(() => {
    if (meeting && syncedMeetingRef.current !== meeting.id) {
      syncedMeetingRef.current = meeting.id;
      setTopic(meeting.topic || '');
      setDomain(meeting.domain || '');
      setGoal(meeting.goal || '');
      setUserStance(meeting.user_stance || '');
      setBgSummary(meeting.background_summary || '');
    }
  }, [meeting]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') toggleContextDrawer(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [toggleContextDrawer]);

  if (!meeting) return null;

  const handleCopyJson = async () => {
    const payload = {
      title: meeting.title || '',
      topic,
      domain,
      goal,
      user_stance: userStance,
      background_summary: bgSummary,
      glossary: glossary.map((g) => ({
        source_term: g.source_term,
        target_term: g.target_term || '',
        note: g.note || '',
      })),
    };
    try {
      await navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
      setCopiedJson(true);
      pushToast('info', '已复制会议资料与术语 JSON');
      window.setTimeout(() => setCopiedJson(false), 1600);
    } catch {
      pushToast('error', '复制失败，请检查剪贴板权限');
    }
  };

  const applyParsedJsonObject = async (rawText: string): Promise<boolean> => {
    const cleaned = rawText
      .trim()
      .replace(/^```(?:json)?\s*/i, '')
      .replace(/\s*```$/i, '')
      .trim();
    let obj: Record<string, unknown>;
    try {
      const parsed = JSON.parse(cleaned);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return false;
      }
      obj = parsed as Record<string, unknown>;
    } catch {
      return false;
    }

    const pickStr = (...keys: string[]): string | undefined => {
      for (const k of keys) {
        const v = obj[k];
        if (typeof v === 'string') return v;
      }
      return undefined;
    };

    const nextTitle = pickStr('title', '会议标题', '标题');
    const nextTopic = pickStr('topic', '会议主题', '主题');
    const nextDomain = pickStr('domain', '专业领域', '领域');
    const nextGoal = pickStr('goal', '会议目标', '目标');
    const nextStance = pickStr('user_stance', 'stance', '我方立场', '我方立场与参会人', '立场');
    const nextBg = pickStr('background_summary', 'background', 'summary', '背景摘要', '背景');

    const rawGlossary = obj.glossary ?? obj.terms ?? obj['术语表'] ?? obj['术语'];
    const parsedGlossary: { source_term: string; target_term: string; note: string }[] = [];
    if (Array.isArray(rawGlossary)) {
      for (const item of rawGlossary) {
        if (typeof item === 'string' && item.trim()) {
          parsedGlossary.push({ source_term: item.trim(), target_term: '', note: '' });
        } else if (item && typeof item === 'object') {
          const rec = item as Record<string, unknown>;
          const src = String(rec.source_term ?? rec.term ?? rec.source ?? rec['原词'] ?? '').trim();
          if (src) {
            parsedGlossary.push({
              source_term: src,
              target_term: String(rec.target_term ?? rec.target ?? rec.translation ?? rec['译法'] ?? '').trim(),
              note: String(rec.note ?? rec['备注'] ?? '').trim(),
            });
          }
        }
      }
    }

    const payload: {
      title?: string;
      topic?: string;
      domain?: string;
      goal?: string;
      user_stance?: string;
      background_summary?: string;
      glossary?: { source_term: string; target_term: string; note: string }[];
    } = {};
    if (nextTitle !== undefined && nextTitle.trim()) payload.title = nextTitle.trim();
    if (nextTopic !== undefined) payload.topic = nextTopic;
    if (nextDomain !== undefined) payload.domain = nextDomain;
    if (nextGoal !== undefined) payload.goal = nextGoal;
    if (nextStance !== undefined) payload.user_stance = nextStance;
    if (nextBg !== undefined) payload.background_summary = nextBg;
    if (parsedGlossary.length > 0) payload.glossary = parsedGlossary;

    const metaCount = Object.keys(payload).filter((k) => k !== 'glossary').length;
    if (metaCount === 0 && parsedGlossary.length === 0) {
      return false;
    }

    const targetMeetingId = meeting.id;
    setImportingJson(true);
    try {
      // Atomic lossless JSON import endpoint (preserves commas, '=', '|' inside glossary terms & rolls back on error)
      const res = await api.importContextJson(targetMeetingId, payload);
      if (useMeetingStore.getState().activeMeetingId !== targetMeetingId) return true;
      if (res.meeting) {
        setMeeting(res.meeting);
        setTopic(res.meeting.topic || '');
        setDomain(res.meeting.domain || '');
        setGoal(res.meeting.goal || '');
        setUserStance(res.meeting.user_stance || '');
        setBgSummary(res.meeting.background_summary || '');
      }
      if (res.glossary) {
        setGlossary(res.glossary, targetMeetingId);
      }
      setShowPasteJson(false);
      setPasteJsonText('');
      pushToast(
        'info',
        `已识别并导入 JSON（${metaCount} 项信息${parsedGlossary.length > 0 ? `，${res.added_glossary_count} 条术语` : ''}）`
      );
      return true;
    } catch (err) {
      pushToast('error', `导入失败：${(err as Error).message}`);
      return true;
    } finally {
      setImportingJson(false);
    }
  };

  const handlePasteJsonButton = async () => {
    if (importingJson) return;
    if (navigator.clipboard?.readText) {
      try {
        const clip = await navigator.clipboard.readText();
        if (clip.trim()) {
          const ok = await applyParsedJsonObject(clip);
          if (ok) return;
          pushToast('warning', '剪贴板内容不是会议资料 JSON，可在下方手动粘贴');
        }
      } catch {
        // Fallback to manual paste area below
      }
    }
    setShowPasteJson((v) => !v);
  };

  const handleSaveMeta = async () => {
    if (savingMeta) return;
    const targetMeetingId = meeting.id;
    setSavingMeta(true);
    try {
      const res = await api.updateMeeting(targetMeetingId, {
        topic,
        domain,
        goal,
        user_stance: userStance,
        background_summary: bgSummary,
      });
      setMeeting(res.meeting);
      pushToast('info', '已保存');
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setSavingMeta(false);
    }
  };

  const handleUploadFiles = async (files: FileList | null) => {
    if (!files || files.length === 0 || uploading) return;
    const targetMeetingId = meeting.id;
    const list = Array.from(files);
    setUploading(true);
    let okCount = 0;
    const failedNames: string[] = [];
    try {
      for (const f of list) {
        try {
          const res = await api.uploadDoc(targetMeetingId, f);
          okCount += 1;
          const st = useMeetingStore.getState();
          if (st.activeMeetingId === targetMeetingId) {
            setDocs([...st.docs, res.doc], targetMeetingId);
          }
        } catch (err) {
          failedNames.push(`${f.name}（${(err as Error).message}）`);
        }
      }
      if (okCount > 0 && failedNames.length === 0) {
        pushToast('info', `已详细整理并导入 ${okCount} 份文档`);
      } else if (okCount > 0 && failedNames.length > 0) {
        pushToast('warning', `成功 ${okCount} 份，失败 ${failedNames.length} 份：${failedNames[0]}`);
      } else if (failedNames.length > 0) {
        pushToast('error', `导入失败：${failedNames[0]}`);
      }
    } finally {
      setUploading(false);
    }
  };

  const handleDeleteDoc = async (docId: string) => {
    const targetMeetingId = meeting.id;
    try {
      await api.deleteDoc(docId);
      setDocs(
        useMeetingStore.getState().docs.filter((d) => d.id !== docId),
        targetMeetingId
      );
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  };

  const handleExtract = async () => {
    if (extracting) return;
    const targetMeetingId = meeting.id;
    setExtracting(true);
    try {
      const res = await api.extractContext(targetMeetingId);
      if (useMeetingStore.getState().activeMeetingId !== targetMeetingId) return;
      setExtractedDraft({
        background_summary: res.background_summary,
        domain: res.domain,
        glossary: res.glossary.map((g) => ({ ...g, checked: true })),
      });
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setExtracting(false);
    }
  };

  const handleApplyExtracted = async () => {
    if (!extractedDraft || applyingExtracted) return;
    const targetMeetingId = meeting.id;
    setApplyingExtracted(true);
    try {
      const res = await api.applyExtractedContext(targetMeetingId, {
        background_summary: extractedDraft.background_summary,
        domain: extractedDraft.domain,
        glossary: extractedDraft.glossary.filter((g) => g.checked),
      });
      if (useMeetingStore.getState().activeMeetingId !== targetMeetingId) return;
      setMeeting(res.meeting);
      setGlossary(res.glossary, targetMeetingId);
      setBgSummary(res.meeting.background_summary);
      setDomain(res.meeting.domain);
      setExtractedDraft(null);
      pushToast('info', '已生效');
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setApplyingExtracted(false);
    }
  };

  const handleAddTerm = async () => {
    if (!newSrc.trim() || addingTerm) return;
    const targetMeetingId = meeting.id;
    setAddingTerm(true);
    try {
      const res = await api.addGlossary(targetMeetingId, {
        source_term: newSrc.trim(),
        target_term: newTgt.trim(),
        note: newNote.trim(),
      });
      const st = useMeetingStore.getState();
      if (st.activeMeetingId === targetMeetingId) {
        const cur = st.glossary;
        const exists = cur.some((g) => g.id === res.term.id);
        setGlossary(
          exists ? cur.map((g) => (g.id === res.term.id ? res.term : g)) : [...cur, res.term],
          targetMeetingId
        );
      }
      setNewSrc('');
      setNewTgt('');
      setNewNote('');
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setAddingTerm(false);
    }
  };

  const handleBatchAdd = async () => {
    if (!batchLines.trim() || addingTerm) return;
    const targetMeetingId = meeting.id;
    setAddingTerm(true);
    try {
      const res = await api.batchAddGlossary(targetMeetingId, batchLines);
      setGlossary(res.glossary, targetMeetingId);
      setBatchLines('');
      setBatchMode(false);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setAddingTerm(false);
    }
  };

  const handleDeleteTerm = async (id: string) => {
    const targetMeetingId = meeting.id;
    try {
      await api.deleteGlossary(id);
      setGlossary(
        useMeetingStore.getState().glossary.filter((g) => g.id !== id),
        targetMeetingId
      );
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  };

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end"
      style={{ background: 'var(--scrim)', backdropFilter: 'blur(3px)' }}
      onClick={() => toggleContextDrawer(false)}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="shadow-desktop flex h-full w-full max-w-lg flex-col"
        style={{ background: 'var(--bg-canvas)' }}
      >
        <div
          className="flex items-center justify-between gap-2 px-6 py-4"
          style={{ borderBottom: '1px solid var(--divider)' }}
        >
          <h2 className="shrink-0 text-[16px] font-semibold">背景资料</h2>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handleCopyJson}
              title="将当前会议信息与术语表复制为 JSON，方便复用"
              className="tactile btn-surface inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
            >
              {copiedJson ? (
                <Check size={12} style={{ color: 'var(--correct-badge)' }} />
              ) : (
                <Copy size={12} />
              )}
              <span>{copiedJson ? '已复制' : '复制 JSON'}</span>
            </button>
            <button
              type="button"
              disabled={importingJson}
              onClick={handlePasteJsonButton}
              title="从剪贴板识别 JSON 并一键填入保存会议信息与术语表"
              className="tactile inline-flex h-8 shrink-0 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
              style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
            >
              {importingJson ? (
                <Loader2 size={12} className="animate-spin" />
              ) : (
                <ClipboardPaste size={12} />
              )}
              <span>粘贴 JSON</span>
            </button>
            <button
              onClick={() => toggleContextDrawer(false)}
              className="tactile btn-surface icon-btn ml-0.5"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        <div className="no-scrollbar flex-1 space-y-6 overflow-y-auto p-6">
          {showPasteJson && (
            <div
              className="space-y-2.5 rounded-[14px] p-3.5"
              style={{ background: 'var(--surface)' }}
            >
              <div className="flex items-center justify-between">
                <span className="text-[12px] font-semibold" style={{ color: 'var(--ink-primary)' }}>
                  粘贴会议资料 JSON
                </span>
                <button
                  onClick={() => setShowPasteJson(false)}
                  className="bg-transparent p-0.5"
                  style={{ color: 'var(--ink-muted)' }}
                >
                  <X size={13} />
                </button>
              </div>
              <textarea
                rows={4}
                autoFocus
                value={pasteJsonText}
                onChange={(e) => setPasteJsonText(e.target.value)}
                placeholder={'粘贴 JSON（支持 topic / domain / goal / user_stance / background_summary / glossary）'}
                className="input-flat font-mono-meta p-2.5 text-[12px] leading-relaxed"
                style={{ background: 'var(--bg-canvas)' }}
              />
              <div className="flex justify-end gap-1.5">
                <button
                  onClick={() => setShowPasteJson(false)}
                  className="tactile btn-surface h-8 rounded-[9px] px-3 text-[12px]"
                >
                  取消
                </button>
                <button
                  disabled={importingJson || !pasteJsonText.trim()}
                  onClick={async () => {
                    const ok = await applyParsedJsonObject(pasteJsonText);
                    if (!ok) {
                      pushToast('warning', '未识别到有效的会议资料 JSON，请检查格式');
                    }
                  }}
                  className="tactile btn-cta h-8 rounded-[9px] px-3 text-[12px] font-medium"
                >
                  识别并填入
                </button>
              </div>
            </div>
          )}
          {/* 1. Meta */}
          <section className="space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[12.5px] font-semibold" style={{ color: 'var(--ink-secondary)' }}>
                会议信息
              </span>
              <button
                disabled={savingMeta}
                onClick={handleSaveMeta}
                className="tactile btn-cta inline-flex h-8 items-center gap-1 rounded-[10px] px-3 text-[12px] font-medium"
              >
                {savingMeta && <Loader2 size={12} className="animate-spin" />}
                <span>保存</span>
              </button>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <input
                value={topic}
                onChange={(e) => setTopic(e.target.value)}
                placeholder="主题"
                className="input-flat h-10 px-3 text-[13px]"
              />
              <input
                value={domain}
                onChange={(e) => setDomain(e.target.value)}
                placeholder="领域"
                className="input-flat h-10 px-3 text-[13px]"
              />
            </div>

            <input
              value={goal}
              onChange={(e) => setGoal(e.target.value)}
              placeholder="目标"
              className="input-flat h-10 px-3 text-[13px]"
            />
            <input
              value={userStance}
              onChange={(e) => setUserStance(e.target.value)}
              placeholder="我方立场与参会人"
              className="input-flat h-10 px-3 text-[13px]"
            />
            <textarea
              rows={3}
              value={bgSummary}
              onChange={(e) => setBgSummary(e.target.value)}
              placeholder="背景摘要"
              className="input-flat p-3 text-[13px] leading-relaxed"
            />
          </section>

          {/* 2. Documents */}
          <section className="space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[12.5px] font-semibold" style={{ color: 'var(--ink-secondary)' }}>
                背景文档 ({docs.length})
              </span>
              <div className="flex items-center gap-1.5">
                {docs.length > 0 && (
                  <button
                    disabled={extracting}
                    onClick={handleExtract}
                    className="tactile inline-flex h-8 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
                    style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
                  >
                    {extracting ? <Loader2 size={12} className="animate-spin" /> : <Sparkles size={12} />}
                    <span>AI 提炼</span>
                  </button>
                )}
                <input
                  ref={fileRef}
                  type="file"
                  multiple
                  accept=".pdf,.docx,.md,.txt"
                  className="hidden"
                  onChange={(e) => {
                    handleUploadFiles(e.target.files);
                    e.target.value = '';
                  }}
                />
                <button
                  disabled={uploading}
                  onClick={() => fileRef.current?.click()}
                  className="tactile btn-surface inline-flex h-8 items-center gap-1 rounded-[10px] px-2.5 text-[12px] font-medium"
                >
                  {uploading ? <Loader2 size={12} className="animate-spin" /> : <Upload size={12} />}
                  <span>上传</span>
                </button>
              </div>
            </div>

            {docs.length === 0 ? (
              <div
                onClick={() => {
                  if (!uploading) fileRef.current?.click();
                }}
                className="tactile cursor-pointer rounded-[14px] p-5 text-center text-[12.5px]"
                style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
              >
                PDF / DOCX / MD / TXT
              </div>
            ) : (
              <div className="space-y-2">
                {docs.map((d) => {
                  const thumbUrl = extractUploadUrl(d.thumb_path);
                  return (
                    <div
                      key={d.id}
                      className="flex items-start justify-between gap-2.5 rounded-[14px] p-3"
                      style={{ background: 'var(--surface)' }}
                    >
                      <div className="flex min-w-0 items-start gap-2.5">
                        {d.doc_type === 'image' && thumbUrl ? (
                          <img
                            src={thumbUrl}
                            alt={d.filename}
                            className="h-10 w-13 shrink-0 rounded-[8px] object-cover"
                          />
                        ) : (
                          <div
                            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-[10px]"
                            style={{ background: 'var(--bg-canvas)', color: 'var(--ink-secondary)' }}
                          >
                            {d.doc_type === 'image' ? <ImageIcon size={15} /> : <FileText size={15} />}
                          </div>
                        )}
                        <div className="min-w-0">
                          <p className="truncate text-[13px] font-medium">{d.filename}</p>
                          <div className="mt-1 flex items-center gap-1.5 text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                            <span className="uppercase">{d.doc_type}</span>
                            <span>·</span>
                            <span>{Math.max(1, Math.round((d.file_size_bytes || 0) / 1024))} KB</span>
                            {d.parse_status === 'failed' ? (
                              <span
                                title={d.error_message || '解析失败'}
                                className="rounded-[5px] px-1.5 py-[1px] text-[10px] font-medium"
                                style={{ background: 'var(--wrong-fill)', color: 'var(--wrong-ink)' }}
                              >
                                解析失败
                              </span>
                            ) : (
                              <span
                                className="rounded-[5px] px-1.5 py-[1px] text-[10px] font-medium"
                                style={{ background: 'var(--correct-fill)', color: 'var(--correct-ink)' }}
                              >
                                已整理入背景
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                      <button
                        onClick={() => handleDeleteDoc(d.id)}
                        className="tactile shrink-0 bg-transparent p-1"
                        style={{ color: 'var(--ink-muted)' }}
                      >
                        <Trash2 size={13} />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}

            {extractedDraft && (
              <div className="space-y-3 rounded-[16px] p-4" style={{ background: 'var(--selected-fill)' }}>
                <div className="flex items-center justify-between">
                  <span className="text-[12.5px] font-semibold" style={{ color: 'var(--selected-ink)' }}>
                    提炼结果
                  </span>
                  <button onClick={() => setExtractedDraft(null)}>
                    <X size={14} />
                  </button>
                </div>
                <textarea
                  rows={4}
                  value={extractedDraft.background_summary}
                  onChange={(e) =>
                    setExtractedDraft({ ...extractedDraft, background_summary: e.target.value })
                  }
                  className="input-flat p-2.5 text-[12.5px]"
                  style={{ background: 'var(--bg-canvas)' }}
                />
                <div className="max-h-36 space-y-1 overflow-y-auto">
                  {extractedDraft.glossary.map((g, i) => (
                    <label key={i} className="flex items-center gap-2 text-[12px]">
                      <input
                        type="checkbox"
                        checked={g.checked}
                        onChange={(e) => {
                          const next = extractedDraft.glossary.slice();
                          next[i] = { ...next[i], checked: e.target.checked };
                          setExtractedDraft({ ...extractedDraft, glossary: next });
                        }}
                        className="accent-[var(--selected-badge)]"
                      />
                      <span className="font-medium">{g.source_term}</span>
                      {g.target_term && <span style={{ color: 'var(--ink-secondary)' }}>→ {g.target_term}</span>}
                    </label>
                  ))}
                </div>
                <div className="flex justify-end gap-2">
                  <button
                    onClick={() => setExtractedDraft(null)}
                    className="tactile btn-surface h-8 rounded-[10px] px-3 text-[12px]"
                  >
                    取消
                  </button>
                  <button
                    disabled={applyingExtracted}
                    onClick={handleApplyExtracted}
                    className="tactile btn-cta h-8 rounded-[10px] px-3 text-[12px] font-medium"
                  >
                    {applyingExtracted ? '应用中…' : '应用'}
                  </button>
                </div>
              </div>
            )}
          </section>

          {/* 3. Glossary */}
          <section className="space-y-2.5">
            <div className="flex items-center justify-between">
              <span className="text-[12.5px] font-semibold" style={{ color: 'var(--ink-secondary)' }}>
                术语表 ({glossary.length})
              </span>
              <button
                onClick={() => setBatchMode((v) => !v)}
                className="tactile rounded-[8px] bg-transparent px-2 py-1 text-[12px] font-medium"
                style={{ color: 'var(--selected-ink)' }}
              >
                {batchMode ? '单条' : '批量'}
              </button>
            </div>

            {batchMode ? (
              <div className="space-y-2">
                <textarea
                  rows={4}
                  value={batchLines}
                  onChange={(e) => setBatchLines(e.target.value)}
                  placeholder={'每行一条：原词 | 译法'}
                  className="input-flat p-3 text-[12.5px]"
                />
                <button
                  disabled={addingTerm}
                  onClick={handleBatchAdd}
                  className="tactile btn-cta h-8 rounded-[10px] px-3 text-[12px] font-medium"
                >
                  {addingTerm ? '导入中…' : '导入'}
                </button>
              </div>
            ) : (
              <div className="flex gap-1.5">
                <input
                  value={newSrc}
                  onChange={(e) => setNewSrc(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    if (e.key === 'Enter') handleAddTerm();
                  }}
                  placeholder="原词"
                  className="input-flat h-9 w-1/3 px-2.5 text-[12.5px]"
                />
                <input
                  value={newTgt}
                  onChange={(e) => setNewTgt(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    if (e.key === 'Enter') handleAddTerm();
                  }}
                  placeholder="译法"
                  className="input-flat h-9 w-1/3 px-2.5 text-[12.5px]"
                />
                <input
                  value={newNote}
                  onChange={(e) => setNewNote(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.nativeEvent.isComposing || e.keyCode === 229) return;
                    if (e.key === 'Enter') handleAddTerm();
                  }}
                  placeholder="备注"
                  className="input-flat h-9 flex-1 px-2.5 text-[12.5px]"
                />
                <button
                  disabled={addingTerm}
                  onClick={handleAddTerm}
                  className="tactile btn-cta flex h-9 w-9 shrink-0 items-center justify-center rounded-[11px]"
                >
                  <Plus size={14} />
                </button>
              </div>
            )}

            <div className="space-y-1.5">
              {glossary.map((g) => (
                <div
                  key={g.id}
                  className="flex items-center justify-between gap-2 rounded-[11px] px-3 py-2 text-[12.5px]"
                  style={{ background: 'var(--surface)' }}
                >
                  <div className="min-w-0 truncate">
                    <span className="font-medium">{g.source_term}</span>
                    {g.target_term && (
                      <span className="mx-1.5" style={{ color: 'var(--ink-secondary)' }}>
                        → {g.target_term}
                      </span>
                    )}
                  </div>
                  <button
                    onClick={() => handleDeleteTerm(g.id)}
                    className="tactile shrink-0 bg-transparent"
                    style={{ color: 'var(--ink-muted)' }}
                  >
                    <Trash2 size={12} />
                  </button>
                </div>
              ))}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
};
