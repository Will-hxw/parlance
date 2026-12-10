import React, { useCallback, useEffect, useState } from 'react';
import { ChevronDown, ChevronUp, Power, RefreshCw, Trash2 } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import type { DebugLogEntry } from '../types/meeting';

function formatTimer(sec: number): string {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function formatLocalTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(11, 19);
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:${String(d.getSeconds()).padStart(2, '0')}`;
}

const RecordingTimer: React.FC = React.memo(() => {
  const recordingSec = useMeetingStore((s) => s.recordingSec);
  return <span>{formatTimer(recordingSec)}</span>;
});
RecordingTimer.displayName = 'RecordingTimer';

export const DebugDrawer: React.FC = () => {
  const { showDebugDrawer, toggleDebugDrawer, pushToast } = useMeetingStore(
    useShallow((s) => ({
      showDebugDrawer: s.showDebugDrawer,
      toggleDebugDrawer: s.toggleDebugDrawer,
      pushToast: s.pushToast,
    }))
  );
  const [logs, setLogs] = useState<DebugLogEntry[]>([]);
  const [shuttingDown, setShuttingDown] = useState(false);

  const handleShutdown = async () => {
    if (shuttingDown) return;
    if (!window.confirm('确认彻底退出 Parlance 后台服务？')) return;
    setShuttingDown(true);
    try {
      const res = await fetch('/api/system/shutdown', {
        method: 'POST',
        headers: { 'X-Parlance-Control': '1' },
      });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`);
      }
      pushToast('info', '服务已安全停止，现在可以关闭此窗口');
      window.setTimeout(() => window.close(), 350);
    } catch (err) {
      setShuttingDown(false);
      pushToast('error', `退出请求失败：${(err as Error).message}`);
    }
  };

  const fetchLogs = useCallback(async () => {
    try {
      const res = await api.getDebugLogs(150);
      setLogs(res.logs);
    } catch {
      // ignore transient errors
    }
  }, []);

  useEffect(() => {
    if (!showDebugDrawer) return;
    let cancelled = false;
    let timer: number | null = null;

    const loop = async () => {
      try {
        const res = await api.getDebugLogs(150);
        if (!cancelled) setLogs(res.logs);
      } catch {
        // ignore
      }
      if (!cancelled) {
        timer = window.setTimeout(loop, 2500);
      }
    };
    loop();

    return () => {
      cancelled = true;
      if (timer !== null) clearTimeout(timer);
    };
  }, [showDebugDrawer]);

  const handleClearLogs = async () => {
    try {
      await api.clearDebugLogs();
      setLogs([]);
    } catch (err) {
      pushToast('error', `清空日志失败：${(err as Error).message}`);
    }
  };

  return (
    <footer
      className="shrink-0 select-none"
      style={{ background: 'var(--bg-canvas)', borderTop: '1px solid var(--divider)' }}
    >
      {showDebugDrawer && (
        <div
          className="h-40 overflow-y-auto px-4 py-2.5 font-mono-meta text-[11px]"
          style={{ background: 'var(--surface)', borderBottom: '1px solid var(--divider)' }}
        >
          <div className="mb-1.5 flex items-center justify-between">
            <span style={{ color: 'var(--ink-muted)' }}>诊断日志</span>
            <div className="flex items-center gap-2.5">
              <button
                onClick={fetchLogs}
                className="tactile flex items-center gap-1 bg-transparent"
                style={{ color: 'var(--ink-secondary)' }}
              >
                <RefreshCw size={11} /> 刷新
              </button>
              <button
                onClick={handleClearLogs}
                className="tactile flex items-center gap-1 bg-transparent"
                style={{ color: 'var(--ink-muted)' }}
              >
                <Trash2 size={11} /> 清空
              </button>
            </div>
          </div>
          {logs.length === 0 ? (
            <p style={{ color: 'var(--ink-muted)' }}>暂无日志</p>
          ) : (
            logs.map((l) => (
              <div key={l.seq} className="leading-relaxed">
                <span style={{ color: 'var(--ink-muted)' }}>{formatLocalTime(l.ts)}</span>{' '}
                <span
                  style={{
                    color:
                      l.level === 'ERROR'
                        ? 'var(--wrong-ink)'
                        : l.level === 'WARNING'
                          ? 'var(--missed-ink)'
                          : 'var(--correct-ink)',
                  }}
                >
                  [{l.level}]
                </span>{' '}
                <span style={{ color: 'var(--ink-primary)' }}>{l.message}</span>
              </div>
            ))
          )}
        </div>
      )}

      <div
        className="font-mono-meta flex h-7 items-center justify-between px-4 text-[11px]"
        style={{ color: 'var(--ink-muted)' }}
      >
        <RecordingTimer />
        <div className="flex items-center gap-3">
          <button
            onClick={() => toggleDebugDrawer()}
            className="tactile flex items-center gap-1 bg-transparent hover:text-[var(--ink-primary)]"
            style={{ color: 'var(--ink-muted)' }}
          >
            <span>日志</span>
            {showDebugDrawer ? <ChevronDown size={11} /> : <ChevronUp size={11} />}
          </button>
          <button
            disabled={shuttingDown}
            onClick={handleShutdown}
            title="彻底退出后台服务"
            className="tactile flex items-center gap-1 bg-transparent hover:text-[var(--wrong-ink)]"
            style={{ color: 'var(--ink-muted)' }}
          >
            <Power size={11} />
            <span>退出</span>
          </button>
        </div>
      </div>
    </footer>
  );
};
