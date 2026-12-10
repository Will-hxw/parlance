import React, { useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { MeetingWebSocketClient } from './api/client';
import { AdvisorPanel } from './components/AdvisorPanel';
import { ChatColumn } from './components/ChatColumn';
import { ContextDrawer } from './components/ContextDrawer';
import { DebugDrawer } from './components/DebugDrawer';
import { ErrorBoundary } from './components/ErrorBoundary';
import { HistorySidebar } from './components/HistorySidebar';
import { SettingsModal } from './components/SettingsModal';
import { TimelinePanel } from './components/TimelinePanel';
import { TopBar } from './components/TopBar';
import { useMeetingStore } from './stores/meetingStore';

interface SplitWidths {
  col1: number;
  col2: number;
  twoLeft: number;
}

function loadInitialWidths(): SplitWidths {
  const c1Raw = Number(window.localStorage.getItem('meeting_ai_col1'));
  const c2Raw = Number(window.localStorage.getItem('meeting_ai_col2'));
  const twoRaw = Number(window.localStorage.getItem('meeting_ai_two_col'));
  let col1 = c1Raw >= 30 && c1Raw <= 56 ? c1Raw : 43;
  let col2 = c2Raw >= 22 && c2Raw <= 46 ? c2Raw : 30;
  if (col1 + col2 > 78) {
    col2 = Math.max(22, 78 - col1);
    if (col1 + col2 > 78) col1 = 78 - col2;
  }
  const twoLeft = twoRaw >= 40 && twoRaw <= 74 ? twoRaw : 58;
  return { col1, col2, twoLeft };
}

export default function App() {
  const {
    activeMeetingId,
    showHistory,
    showChatColumn,
    showContextDrawer,
    showSettings,
    toasts,
    initApp,
    handleWsEvent,
    setWsConnected,
    dismissToast,
  } = useMeetingStore(
    useShallow((s) => ({
      activeMeetingId: s.activeMeetingId,
      showHistory: s.showHistory,
      showChatColumn: s.showChatColumn,
      showContextDrawer: s.showContextDrawer,
      showSettings: s.showSettings,
      toasts: s.toasts,
      initApp: s.initApp,
      handleWsEvent: s.handleWsEvent,
      setWsConnected: s.setWsConnected,
      dismissToast: s.dismissToast,
    }))
  );

  const [widths, setWidths] = useState<SplitWidths>(loadInitialWidths);
  const widthsRef = useRef<SplitWidths>(widths);
  widthsRef.current = widths;

  const draggingRef = useRef<null | 'd1' | 'd2' | 'two'>(null);
  const mainContainerRef = useRef<HTMLDivElement>(null);
  const wsRef = useRef<MeetingWebSocketClient | null>(null);

  useEffect(() => {
    initApp();
  }, [initApp]);

  useEffect(() => {
    if (!activeMeetingId) return;
    if (!wsRef.current) {
      wsRef.current = new MeetingWebSocketClient(handleWsEvent, setWsConnected);
    }
    wsRef.current.connect(activeMeetingId);
    return () => {
      wsRef.current?.disconnect();
    };
  }, [activeMeetingId, handleWsEvent, setWsConnected]);

  useEffect(() => {
    const persistWidths = () => {
      const cur = widthsRef.current;
      window.localStorage.setItem('meeting_ai_col1', String(Math.round(cur.col1 * 10) / 10));
      window.localStorage.setItem('meeting_ai_col2', String(Math.round(cur.col2 * 10) / 10));
      window.localStorage.setItem('meeting_ai_two_col', String(Math.round(cur.twoLeft * 10) / 10));
    };

    const onMove = (e: MouseEvent) => {
      const mode = draggingRef.current;
      if (!mode || !mainContainerRef.current) return;
      const rect = mainContainerRef.current.getBoundingClientRect();
      if (rect.width <= 0) return;
      const rawPct = ((e.clientX - rect.left) / rect.width) * 100;

      setWidths((prev) => {
        if (mode === 'two') {
          return { ...prev, twoLeft: Math.max(40, Math.min(74, rawPct)) };
        }
        if (mode === 'd1') {
          const boundary2 = Math.min(78, prev.col1 + prev.col2);
          const nextCol1 = Math.max(30, Math.min(56, Math.min(boundary2 - 22, rawPct)));
          const nextCol2 = Math.max(22, boundary2 - nextCol1);
          return { ...prev, col1: nextCol1, col2: nextCol2 };
        }
        // mode === 'd2': keep Col2 >= 22% and Col3 >= 22% (boundary2 <= 78%)
        const minBoundary2 = prev.col1 + 22;
        const maxBoundary2 = 78;
        const nextBoundary2 = Math.max(minBoundary2, Math.min(maxBoundary2, rawPct));
        return { ...prev, col2: Math.max(22, nextBoundary2 - prev.col1) };
      });
    };

    const finishDrag = () => {
      if (!draggingRef.current) return;
      draggingRef.current = null;
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      persistWidths();
    };

    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', finishDrag);
    window.addEventListener('blur', finishDrag);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', finishDrag);
      window.removeEventListener('blur', finishDrag);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    };
  }, []);

  const startDrag = (mode: 'd1' | 'd2' | 'two') => {
    draggingRef.current = mode;
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
  };

  const col3Pct = Math.max(22, 100 - widths.col1 - widths.col2);
  const meetingKey = activeMeetingId || 'empty';

  return (
    <div
      className="flex h-screen w-screen flex-col overflow-hidden"
      style={{ background: 'var(--bg-canvas)', color: 'var(--ink-primary)' }}
    >
      <TopBar />

      <div className="flex min-h-0 flex-1 overflow-hidden">
        {showHistory && (
          <ErrorBoundary name="历史">
            <HistorySidebar />
          </ErrorBoundary>
        )}

        <main ref={mainContainerRef} className="flex min-w-0 flex-1 overflow-hidden">
          {showChatColumn ? (
            <>
              <div style={{ width: `${widths.col1}%` }} className="h-full min-w-0">
                <ErrorBoundary name="时间线" resetKey={meetingKey}>
                  <TimelinePanel key={meetingKey} />
                </ErrorBoundary>
              </div>

              <div
                onMouseDown={() => startDrag('d1')}
                className="group relative z-10 -mx-[2px] flex w-[5px] shrink-0 cursor-col-resize justify-center"
              >
                <div
                  className="h-full w-[1px] transition-all group-hover:w-[2px] group-hover:bg-[var(--selected-badge)]"
                  style={{ background: 'var(--divider)' }}
                />
              </div>

              <div style={{ width: `${widths.col2}%` }} className="h-full min-w-0">
                <ErrorBoundary name="参谋" resetKey={meetingKey}>
                  <AdvisorPanel key={meetingKey} />
                </ErrorBoundary>
              </div>

              <div
                onMouseDown={() => startDrag('d2')}
                className="group relative z-10 -mx-[2px] flex w-[5px] shrink-0 cursor-col-resize justify-center"
              >
                <div
                  className="h-full w-[1px] transition-all group-hover:w-[2px] group-hover:bg-[var(--selected-badge)]"
                  style={{ background: 'var(--divider)' }}
                />
              </div>

              <div style={{ width: `${col3Pct}%` }} className="h-full min-w-0">
                <ErrorBoundary name="对话" resetKey={meetingKey}>
                  <ChatColumn key={meetingKey} />
                </ErrorBoundary>
              </div>
            </>
          ) : (
            <>
              <div style={{ width: `${widths.twoLeft}%` }} className="h-full min-w-0">
                <ErrorBoundary name="时间线" resetKey={meetingKey}>
                  <TimelinePanel key={meetingKey} />
                </ErrorBoundary>
              </div>

              <div
                onMouseDown={() => startDrag('two')}
                className="group relative z-10 -mx-[2px] flex w-[5px] shrink-0 cursor-col-resize justify-center"
              >
                <div
                  className="h-full w-[1px] transition-all group-hover:w-[2px] group-hover:bg-[var(--selected-badge)]"
                  style={{ background: 'var(--divider)' }}
                />
              </div>

              <div style={{ width: `${100 - widths.twoLeft}%` }} className="h-full min-w-0">
                <ErrorBoundary name="参谋" resetKey={meetingKey}>
                  <AdvisorPanel key={meetingKey} />
                </ErrorBoundary>
              </div>
            </>
          )}
        </main>
      </div>

      <DebugDrawer />

      {showContextDrawer && (
        <ErrorBoundary name="资料" resetKey={meetingKey}>
          <ContextDrawer key={meetingKey} />
        </ErrorBoundary>
      )}
      {showSettings && (
        <ErrorBoundary name="设置">
          <SettingsModal />
        </ErrorBoundary>
      )}

      {/* Minimalist top-center floating toasts */}
      {toasts.length > 0 && (
        <div className="pointer-events-none fixed left-1/2 top-16 z-50 flex -translate-x-1/2 flex-col items-center gap-1.5">
          {toasts.map((t) => (
            <div
              key={t.id}
              className="animate-popover shadow-desktop pointer-events-auto flex max-w-md items-center gap-2.5 rounded-[14px] px-3.5 py-2 text-[12.5px] font-medium"
              style={{
                background:
                  t.level === 'error'
                    ? 'var(--wrong-fill)'
                    : t.level === 'warning'
                      ? 'var(--missed-fill)'
                      : 'var(--bg-canvas)',
                color:
                  t.level === 'error'
                    ? 'var(--wrong-ink)'
                    : t.level === 'warning'
                      ? 'var(--missed-ink)'
                      : 'var(--ink-primary)',
              }}
            >
              <span>{t.message}</span>
              <button
                onClick={() => dismissToast(t.id)}
                className="bg-transparent"
                style={{ color: 'var(--ink-muted)' }}
              >
                <X size={12} />
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
