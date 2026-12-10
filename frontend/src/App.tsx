import React, { useEffect, useRef, useState } from 'react';
import { X } from 'lucide-react';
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
  } = useMeetingStore();

  // Three-column widths (Timeline / Advisor / Chat) persisted in localStorage
  const [col1Pct, setCol1Pct] = useState(() => {
    const v = Number(window.localStorage.getItem('meeting_ai_col1'));
    return v >= 30 && v <= 56 ? v : 43;
  });
  const [col2Pct, setCol2Pct] = useState(() => {
    const v = Number(window.localStorage.getItem('meeting_ai_col2'));
    return v >= 22 && v <= 46 ? v : 30;
  });
  // Two-column width when Chat column is collapsed
  const [twoColLeftPct, setTwoColLeftPct] = useState(() => {
    const v = Number(window.localStorage.getItem('meeting_ai_two_col'));
    return v >= 40 && v <= 74 ? v : 58;
  });

  const draggingRef = useRef<null | 'd1' | 'd2' | 'two'>(null);
  const mainContainerRef = useRef<HTMLDivElement>(null);
  const wsRef = useRef<MeetingWebSocketClient | null>(null);

  useEffect(() => {
    window.localStorage.setItem('meeting_ai_col1', String(Math.round(col1Pct * 10) / 10));
    window.localStorage.setItem('meeting_ai_col2', String(Math.round(col2Pct * 10) / 10));
    window.localStorage.setItem('meeting_ai_two_col', String(Math.round(twoColLeftPct * 10) / 10));
  }, [col1Pct, col2Pct, twoColLeftPct]);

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
    const onMove = (e: MouseEvent) => {
      const mode = draggingRef.current;
      if (!mode || !mainContainerRef.current) return;
      const rect = mainContainerRef.current.getBoundingClientRect();
      const rawPct = ((e.clientX - rect.left) / rect.width) * 100;

      if (mode === 'two') {
        setTwoColLeftPct(Math.max(40, Math.min(74, rawPct)));
      } else if (mode === 'd1') {
        // Dragging divider between Col1 (Timeline) and Col2 (Advisor)
        setCol1Pct((prevCol1) => {
          const boundary2 = prevCol1 + col2Pct;
          const nextCol1 = Math.max(30, Math.min(boundary2 - 22, rawPct));
          setCol2Pct(boundary2 - nextCol1);
          return nextCol1;
        });
      } else if (mode === 'd2') {
        // Dragging divider between Col2 (Advisor) and Col3 (Chat)
        const minBoundary2 = col1Pct + 22;
        const maxBoundary2 = 78; // keep Col3 >= 22%
        const nextBoundary2 = Math.max(minBoundary2, Math.min(maxBoundary2, rawPct));
        setCol2Pct(nextBoundary2 - col1Pct);
      }
    };
    const onUp = () => {
      draggingRef.current = null;
      document.body.style.cursor = '';
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
  }, [col1Pct, col2Pct]);

  const col3Pct = Math.max(20, 100 - col1Pct - col2Pct);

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
              <div style={{ width: `${col1Pct}%` }} className="h-full min-w-0">
                <ErrorBoundary name="时间线">
                  <TimelinePanel />
                </ErrorBoundary>
              </div>

              <div
                onMouseDown={() => {
                  draggingRef.current = 'd1';
                  document.body.style.cursor = 'col-resize';
                }}
                className="group relative z-10 -mx-[2px] flex w-[5px] shrink-0 cursor-col-resize justify-center"
              >
                <div
                  className="h-full w-[1px] transition-all group-hover:w-[2px] group-hover:bg-[var(--selected-badge)]"
                  style={{ background: 'var(--divider)' }}
                />
              </div>

              <div style={{ width: `${col2Pct}%` }} className="h-full min-w-0">
                <ErrorBoundary name="参谋">
                  <AdvisorPanel />
                </ErrorBoundary>
              </div>

              <div
                onMouseDown={() => {
                  draggingRef.current = 'd2';
                  document.body.style.cursor = 'col-resize';
                }}
                className="group relative z-10 -mx-[2px] flex w-[5px] shrink-0 cursor-col-resize justify-center"
              >
                <div
                  className="h-full w-[1px] transition-all group-hover:w-[2px] group-hover:bg-[var(--selected-badge)]"
                  style={{ background: 'var(--divider)' }}
                />
              </div>

              <div style={{ width: `${col3Pct}%` }} className="h-full min-w-0">
                <ErrorBoundary name="对话">
                  <ChatColumn />
                </ErrorBoundary>
              </div>
            </>
          ) : (
            <>
              <div style={{ width: `${twoColLeftPct}%` }} className="h-full min-w-0">
                <ErrorBoundary name="时间线">
                  <TimelinePanel />
                </ErrorBoundary>
              </div>

              <div
                onMouseDown={() => {
                  draggingRef.current = 'two';
                  document.body.style.cursor = 'col-resize';
                }}
                className="group relative z-10 -mx-[2px] flex w-[5px] shrink-0 cursor-col-resize justify-center"
              >
                <div
                  className="h-full w-[1px] transition-all group-hover:w-[2px] group-hover:bg-[var(--selected-badge)]"
                  style={{ background: 'var(--divider)' }}
                />
              </div>

              <div style={{ width: `${100 - twoColLeftPct}%` }} className="h-full min-w-0">
                <ErrorBoundary name="参谋">
                  <AdvisorPanel />
                </ErrorBoundary>
              </div>
            </>
          )}
        </main>
      </div>

      <DebugDrawer />

      {showContextDrawer && (
        <ErrorBoundary name="资料">
          <ContextDrawer />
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
