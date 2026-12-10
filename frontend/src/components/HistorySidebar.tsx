import React, { useState } from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { useMeetingStore } from '../stores/meetingStore';

function formatDuration(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function formatLocalDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16).replace('T', ' ');
  const mm = String(d.getMonth() + 1).padStart(2, '0');
  const dd = String(d.getDate()).padStart(2, '0');
  const hh = String(d.getHours()).padStart(2, '0');
  const mi = String(d.getMinutes()).padStart(2, '0');
  return `${mm}-${dd} ${hh}:${mi}`;
}

export const HistorySidebar: React.FC = () => {
  const {
    meetings,
    activeMeetingId,
    selectMeeting,
    createAndSelectMeeting,
    deleteMeetingById,
    pushToast,
  } = useMeetingStore(
    useShallow((s) => ({
      meetings: s.meetings,
      activeMeetingId: s.activeMeetingId,
      selectMeeting: s.selectMeeting,
      createAndSelectMeeting: s.createAndSelectMeeting,
      deleteMeetingById: s.deleteMeetingById,
      pushToast: s.pushToast,
    }))
  );

  const [creating, setCreating] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);

  const handleCreate = async () => {
    if (creating) return;
    setCreating(true);
    try {
      await createAndSelectMeeting();
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setCreating(false);
    }
  };

  const handleSelect = async (id: string) => {
    if (id === activeMeetingId) return;
    try {
      await selectMeeting(id);
    } catch (err) {
      pushToast('error', `切换会议失败：${(err as Error).message}`);
    }
  };

  const handleDelete = async (e: React.MouseEvent, id: string, title: string) => {
    e.stopPropagation();
    if (deletingId) return;
    if (!window.confirm(`删除「${title}」？`)) return;
    setDeletingId(id);
    try {
      await deleteMeetingById(id);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setDeletingId(null);
    }
  };

  return (
    <aside
      className="flex h-full w-56 shrink-0 flex-col"
      style={{ background: 'var(--bg-canvas)', borderRight: '1px solid var(--divider)' }}
    >
      <div className="flex h-14 shrink-0 items-center justify-between px-3.5">
        <span className="text-[12.5px] font-semibold" style={{ color: 'var(--ink-secondary)' }}>
          历史
        </span>
        <button
          disabled={creating}
          onClick={handleCreate}
          className="tactile btn-surface inline-flex h-7 items-center gap-1 rounded-[9px] px-2.5 text-[12px] font-medium"
        >
          <Plus size={13} /> 新建
        </button>
      </div>

      <div className="no-scrollbar flex-1 space-y-1 overflow-y-auto px-2.5 pb-3">
        {meetings.map((m) => {
          const active = m.id === activeMeetingId;
          const isRec = m.status === 'recording';
          const isPau = m.status === 'paused';
          return (
            <div
              key={m.id}
              onClick={() => handleSelect(m.id)}
              className="group cursor-pointer rounded-[12px] px-3 py-2.5 transition-colors"
              style={{
                background: active ? 'var(--selected-fill)' : 'transparent',
              }}
            >
              <div className="flex items-center justify-between gap-1.5">
                <div className="flex min-w-0 items-center gap-1.5">
                  {isRec && (
                    <span
                      className="recording-dot h-2 w-2 shrink-0 rounded-full"
                      style={{ background: 'var(--wrong-badge)' }}
                      title="正在录音"
                    />
                  )}
                  <p
                    title={m.title}
                    className="line-clamp-1 text-[13px] font-medium"
                    style={{ color: active ? 'var(--selected-ink)' : 'var(--ink-primary)' }}
                  >
                    {m.title}
                  </p>
                </div>
                <button
                  disabled={Boolean(deletingId)}
                  onClick={(e) => handleDelete(e, m.id, m.title)}
                  title="删除"
                  className="shrink-0 opacity-0 transition group-hover:opacity-100 focus-visible:opacity-100"
                  style={{ color: 'var(--ink-muted)' }}
                >
                  <Trash2 size={12} />
                </button>
              </div>
              <div
                className="font-mono-meta mt-1 flex items-center gap-2 text-[10.5px]"
                style={{ color: 'var(--ink-muted)' }}
              >
                <span>{formatLocalDateTime(m.created_at)}</span>
                <span>{formatDuration(m.duration_sec || 0)}</span>
                {isRec && (
                  <span style={{ color: 'var(--wrong-ink)' }}>录音中</span>
                )}
                {isPau && (
                  <span style={{ color: 'var(--missed-ink)' }}>暂停</span>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </aside>
  );
};
