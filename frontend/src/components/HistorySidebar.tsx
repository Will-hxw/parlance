import React from 'react';
import { Plus, Trash2 } from 'lucide-react';
import { useMeetingStore } from '../stores/meetingStore';

function formatDuration(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export const HistorySidebar: React.FC = () => {
  const {
    meetings,
    activeMeetingId,
    selectMeeting,
    createAndSelectMeeting,
    deleteMeetingById,
    pushToast,
  } = useMeetingStore();

  const handleCreate = async () => {
    try {
      await createAndSelectMeeting();
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  };

  const handleDelete = async (e: React.MouseEvent, id: string, title: string) => {
    e.stopPropagation();
    if (!window.confirm(`删除「${title}」？`)) return;
    try {
      await deleteMeetingById(id);
    } catch (err) {
      pushToast('error', (err as Error).message);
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
          onClick={handleCreate}
          className="tactile btn-surface inline-flex h-7 items-center gap-1 rounded-[9px] px-2.5 text-[12px] font-medium"
        >
          <Plus size={13} /> 新建
        </button>
      </div>

      <div className="no-scrollbar flex-1 space-y-1 overflow-y-auto px-2.5 pb-3">
        {meetings.map((m) => {
          const active = m.id === activeMeetingId;
          return (
            <div
              key={m.id}
              onClick={() => selectMeeting(m.id)}
              className="group cursor-pointer rounded-[12px] px-3 py-2.5 transition-colors"
              style={{
                background: active ? 'var(--selected-fill)' : 'transparent',
              }}
            >
              <div className="flex items-center justify-between gap-1.5">
                <p
                  className="line-clamp-1 text-[13px] font-medium"
                  style={{ color: active ? 'var(--selected-ink)' : 'var(--ink-primary)' }}
                >
                  {m.title}
                </p>
                <button
                  onClick={(e) => handleDelete(e, m.id, m.title)}
                  title="删除"
                  className="opacity-0 transition group-hover:opacity-100"
                  style={{ color: 'var(--ink-muted)' }}
                >
                  <Trash2 size={12} />
                </button>
              </div>
              <div
                className="font-mono-meta mt-1 flex items-center gap-2 text-[10.5px]"
                style={{ color: 'var(--ink-muted)' }}
              >
                <span>{m.created_at.slice(5, 16).replace('T', ' ')}</span>
                <span>{formatDuration(m.duration_sec || 0)}</span>
              </div>
            </div>
          );
        })}
      </div>
    </aside>
  );
};
