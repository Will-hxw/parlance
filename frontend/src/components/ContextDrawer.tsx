import React, { useEffect, useRef, useState } from 'react';
import {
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

  const handleSaveMeta = async () => {
    if (savingMeta) return;
    setSavingMeta(true);
    try {
      const res = await api.updateMeeting(meeting.id, {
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
    setUploading(true);
    let okCount = 0;
    try {
      for (const f of Array.from(files)) {
        const res = await api.uploadDoc(targetMeetingId, f);
        okCount += 1;
        const st = useMeetingStore.getState();
        if (st.activeMeetingId === targetMeetingId) {
          setDocs([...st.docs, res.doc]);
        }
      }
      if (okCount > 0) {
        pushToast('info', `已导入 ${okCount} 份`);
      }
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setUploading(false);
    }
  };

  const handleDeleteDoc = async (docId: string) => {
    try {
      await api.deleteDoc(docId);
      setDocs(useMeetingStore.getState().docs.filter((d) => d.id !== docId));
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  };

  const handleExtract = async () => {
    if (extracting) return;
    setExtracting(true);
    try {
      const res = await api.extractContext(meeting.id);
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
    setApplyingExtracted(true);
    try {
      const res = await api.applyExtractedContext(meeting.id, {
        background_summary: extractedDraft.background_summary,
        domain: extractedDraft.domain,
        glossary: extractedDraft.glossary.filter((g) => g.checked),
      });
      setMeeting(res.meeting);
      setGlossary(res.glossary);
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
    setAddingTerm(true);
    try {
      const res = await api.addGlossary(meeting.id, {
        source_term: newSrc.trim(),
        target_term: newTgt.trim(),
        note: newNote.trim(),
      });
      const cur = useMeetingStore.getState().glossary;
      const exists = cur.some((g) => g.id === res.term.id);
      setGlossary(
        exists ? cur.map((g) => (g.id === res.term.id ? res.term : g)) : [...cur, res.term]
      );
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
    setAddingTerm(true);
    try {
      const res = await api.batchAddGlossary(meeting.id, batchLines);
      setGlossary(res.glossary);
      setBatchLines('');
      setBatchMode(false);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setAddingTerm(false);
    }
  };

  const handleDeleteTerm = async (id: string) => {
    try {
      await api.deleteGlossary(id);
      setGlossary(useMeetingStore.getState().glossary.filter((g) => g.id !== id));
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
          className="flex items-center justify-between px-6 py-4"
          style={{ borderBottom: '1px solid var(--divider)' }}
        >
          <h2 className="text-[16px] font-semibold">背景资料</h2>
          <button
            onClick={() => toggleContextDrawer(false)}
            className="tactile btn-surface icon-btn"
          >
            <X size={16} />
          </button>
        </div>

        <div className="no-scrollbar flex-1 space-y-6 overflow-y-auto p-6">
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
                          <p className="mt-0.5 line-clamp-2 text-[11.5px]" style={{ color: 'var(--ink-muted)' }}>
                            {d.ai_summary || d.raw_text || '已解析'}
                          </p>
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
