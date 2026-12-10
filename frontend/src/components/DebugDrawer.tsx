import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronUp, Power, RefreshCw, Trash2 } from 'lucide-react';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import type { DebugLogEntry } from '../types/meeting';

function formatTimer(sec: number): string {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export const DebugDrawer: React.FC = () => {
  const { recordingSec, showDebugDrawer, toggleDebugDrawer, pushToast } = useMeetingStore();
  const [logs, setLogs] = useState<DebugLogEntry[]>([]);

  const handleShutdown = async () => {
    if (!window.confirm('确认彻底退出 Parlance 后台服务？')) return;
    try {
      await fetch('/api/system/shutdown', { method: 'POST' });
      pushToast('info', '服务已停止，可以关闭窗口');
      window.setTimeout(() => window.close(), 350);
    } catch {
      pushToast('error', '退出请求失败');
    }
  };

  const fetchLogs = async () => {
    try {
      const res = await api.getDebugLogs(150);
      setLogs(res.logs);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    if (!showDebugDrawer) return;
    fetchLogs();
    const timer = window.setInterval(fetchLogs, 2500);
    return () => clearInterval(timer);
  }, [showDebugDrawer]);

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
                onClick={async () => {
                  await api.clearDebugLogs();
                  setLogs([]);
                }}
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
                <span style={{ color: 'var(--ink-muted)' }}>{l.ts.slice(11, 19)}</span>{' '}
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
        <span>{formatTimer(recordingSec)}</span>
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
