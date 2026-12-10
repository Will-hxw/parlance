import React, { useEffect, useRef, useState } from 'react';
import {
  BookOpen,
  ChevronDown,
  Headphones,
  MessageSquare,
  Mic,
  Moon,
  PanelLeft,
  Pause,
  Play,
  RefreshCw,
  Settings,
  Square,
  Sun,
  Volume2,
} from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import type { AudioMode } from '../types/meeting';
import { SelectPicker } from './SelectPicker';

const MODE_LABELS: Record<AudioMode, string> = {
  dual: '双路',
  system: '系统',
  mic: '线下麦',
};

const MODE_HINTS: Record<AudioMode, string> = {
  dual: '线上戴耳机：己方麦 + 系统远端双路独立识别',
  system: '仅录电脑系统声音，自动区分多位远端说话人',
  mic: '线下会议室：单麦自动按声纹区分多位现场说话人',
};

function LevelPill({ level, active, label }: { level: number; active: boolean; label: string }) {
  const pct = Math.min(100, Math.round(level * 100));
  return (
    <div className="flex shrink-0 items-center gap-1.5 whitespace-nowrap" title={`${label} ${pct}%`}>
      <span className="text-[11px]" style={{ color: 'var(--ink-muted)' }}>
        {label}
      </span>
      <div
        className="h-[5px] w-8 overflow-hidden rounded-full"
        style={{ background: 'var(--progress-track)' }}
      >
        <div
          className="h-full rounded-full transition-all duration-75"
          style={{
            width: `${active ? Math.max(6, pct) : 0}%`,
            background: pct > 85 ? 'var(--wrong-badge)' : 'var(--progress-fill)',
          }}
        />
      </div>
    </div>
  );
}

const LiveAudioMeters: React.FC<{ audioMode: AudioMode; isRecording: boolean }> = React.memo(
  ({ audioMode, isRecording }) => {
    const micLevel = useMeetingStore((s) => s.micLevel);
    const systemLevel = useMeetingStore((s) => s.systemLevel);
    return (
      <>
        {(audioMode === 'mic' || audioMode === 'dual') && (
          <LevelPill level={micLevel} active={isRecording} label="麦" />
        )}
        {(audioMode === 'system' || audioMode === 'dual') && (
          <LevelPill level={systemLevel} active={isRecording} label="系统" />
        )}
      </>
    );
  }
);
LiveAudioMeters.displayName = 'LiveAudioMeters';

export const TopBar: React.FC = () => {
  const {
    meeting,
    meetings,
    settings,
    audioDevices,
    sttStatus,
    sttDetail,
    wsConnected,
    docCount,
    glossaryCount,
    showHistory,
    showChatColumn,
    showContextDrawer,
    toggleHistory,
    toggleChatColumn,
    toggleContextDrawer,
    toggleSettings,
    selectMeeting,
    refreshMeetings,
    setMeeting,
    setSettings,
    refreshAudioDevices,
    pushToast,
  } = useMeetingStore(
    useShallow((s) => ({
      meeting: s.meeting,
      meetings: s.meetings,
      settings: s.settings,
      audioDevices: s.audioDevices,
      sttStatus: s.sttStatus,
      sttDetail: s.sttDetail,
      wsConnected: s.wsConnected,
      docCount: s.docs.length,
      glossaryCount: s.glossary.length,
      showHistory: s.showHistory,
      showChatColumn: s.showChatColumn,
      showContextDrawer: s.showContextDrawer,
      toggleHistory: s.toggleHistory,
      toggleChatColumn: s.toggleChatColumn,
      toggleContextDrawer: s.toggleContextDrawer,
      toggleSettings: s.toggleSettings,
      selectMeeting: s.selectMeeting,
      refreshMeetings: s.refreshMeetings,
      setMeeting: s.setMeeting,
      setSettings: s.setSettings,
      refreshAudioDevices: s.refreshAudioDevices,
      pushToast: s.pushToast,
    }))
  );

  const [editingTitle, setEditingTitle] = useState(false);
  const [editingMeetingId, setEditingMeetingId] = useState<string | null>(null);
  const [titleDraft, setTitleDraft] = useState('');
  const [showAudioPopover, setShowAudioPopover] = useState(false);
  const [refreshingDevices, setRefreshingDevices] = useState(false);
  const [busyRecord, setBusyRecord] = useState(false);
  const [audioMode, setAudioMode] = useState<AudioMode>('dual');
  const [micIdx, setMicIdx] = useState<number | null>(null);
  const [sysIdx, setSysIdx] = useState<number | null>(null);
  const [echoGuard, setEchoGuard] = useState(false);

  const popRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setEditingTitle(false);
    setEditingMeetingId(null);
    setShowAudioPopover(false);
    if (meeting) {
      setAudioMode(meeting.audio_mode || 'dual');
      setEchoGuard(Boolean(meeting.echo_guard_enabled));
    }
  }, [meeting?.id, meeting?.audio_mode, meeting?.echo_guard_enabled]);

  useEffect(() => {
    if (!audioDevices) return;
    setMicIdx((prev) => {
      const valid = prev !== null && audioDevices.microphones.some((d) => d.index === prev);
      if (valid) return prev;
      const pref = settings?.audio.mic_device_index ?? null;
      if (pref !== null && audioDevices.microphones.some((d) => d.index === pref)) return pref;
      return audioDevices.default_mic_index;
    });
    setSysIdx((prev) => {
      const valid = prev !== null && audioDevices.loopbacks.some((d) => d.index === prev);
      if (valid) return prev;
      const pref = settings?.audio.system_device_index ?? null;
      if (pref !== null && audioDevices.loopbacks.some((d) => d.index === pref)) return pref;
      return audioDevices.default_loopback_index;
    });
  }, [audioDevices, settings]);

  useEffect(() => {
    if (!showAudioPopover) return;
    const onDocClick = (e: MouseEvent) => {
      if (popRef.current && !popRef.current.contains(e.target as Node)) {
        setShowAudioPopover(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setShowAudioPopover(false);
    };
    document.addEventListener('mousedown', onDocClick);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onDocClick);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [showAudioPopover]);

  if (!meeting) return null;

  const isRecording = meeting.status === 'recording';
  const isPaused = meeting.status === 'paused';
  const audioLocked = isRecording || isPaused;
  const otherRecording = meetings.find((m) => m.id !== meeting.id && m.status === 'recording') || null;

  const handleRefreshDevices = async () => {
    if (refreshingDevices) return;
    setRefreshingDevices(true);
    try {
      await refreshAudioDevices();
    } catch (err) {
      pushToast('error', `刷新音频设备失败：${(err as Error).message}`);
    } finally {
      setRefreshingDevices(false);
    }
  };

  const commitTitle = async () => {
    const targetId = editingMeetingId;
    setEditingTitle(false);
    setEditingMeetingId(null);
    if (!targetId || targetId !== meeting.id) return;
    const trimmed = titleDraft.trim();
    if (!trimmed || trimmed === meeting.title) return;
    try {
      const res = await api.updateMeeting(targetId, { title: trimmed });
      setMeeting(res.meeting);
    } catch (err) {
      pushToast('error', (err as Error).message);
    }
  };

  const handleStart = async () => {
    if (otherRecording) {
      const ok = window.confirm(
        `会议「${otherRecording.title}」正在后台录音中，开启本场录音将自动停止它，确认继续？`
      );
      if (!ok) return;
    }
    setBusyRecord(true);
    try {
      const res = await api.startRecording(meeting.id, {
        mode: audioMode,
        mic_device_index: micIdx,
        system_device_index: sysIdx,
        echo_guard_enabled: echoGuard,
      });
      setMeeting(res.meeting);
      if (otherRecording) {
        await refreshMeetings().catch(() => {});
      }
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setBusyRecord(false);
    }
  };

  const handlePauseResume = async () => {
    setBusyRecord(true);
    try {
      const res = isPaused
        ? await api.resumeRecording(meeting.id)
        : await api.pauseRecording(meeting.id);
      setMeeting(res.meeting);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setBusyRecord(false);
    }
  };

  const handleStop = async () => {
    setBusyRecord(true);
    try {
      const res = await api.stopRecording(meeting.id);
      setMeeting(res.meeting);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setBusyRecord(false);
    }
  };

  const handleToggleEcho = async (next: boolean) => {
    const prev = echoGuard;
    setEchoGuard(next);
    try {
      await api.toggleEchoGuard(meeting.id, next);
    } catch (err) {
      setEchoGuard(prev);
      pushToast('error', `切换防回声失败：${(err as Error).message}`);
    }
  };

  const handleToggleTheme = async () => {
    if (!settings) return;
    const prev = settings;
    const nextTheme = settings.theme === 'dark' ? 'paper' : 'dark';
    const next = { ...settings, theme: nextTheme as 'paper' | 'dark' };
    setSettings(next);
    try {
      await api.saveSettings({ theme: nextTheme });
    } catch (err) {
      setSettings(prev);
      pushToast('error', `保存主题失败：${(err as Error).message}`);
    }
  };

  const sttValues = Object.values(sttStatus);
  let dotColor = 'var(--ink-muted)';
  let statusTitle = wsConnected ? '就绪' : '重连中';
  if (!wsConnected) {
    dotColor = 'var(--missed-badge)';
  } else if (sttValues.some((v) => v === 'error')) {
    dotColor = 'var(--wrong-badge)';
    statusTitle = '识别异常';
  } else if (sttValues.some((v) => v === 'reconnecting' || v === 'connecting')) {
    dotColor = 'var(--missed-badge)';
    statusTitle = '重连中';
  } else if (sttValues.some((v) => v === 'connected')) {
    dotColor = 'var(--correct-badge)';
    statusTitle = '已连接';
  }

  const docTotal = docCount + glossaryCount;

  return (
    <header
      className="flex h-14 shrink-0 items-center justify-between gap-3 px-4 select-none"
      style={{
        background: 'var(--bg-canvas-header)',
        borderBottom: '1px solid var(--divider)',
      }}
    >
      {/* Left: History + Title */}
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <button
          onClick={() => toggleHistory()}
          title="历史"
          className="tactile icon-btn shrink-0"
          style={{
            background: showHistory ? 'var(--selected-fill)' : 'var(--surface)',
            color: showHistory ? 'var(--selected-ink)' : 'var(--ink-secondary)',
          }}
        >
          <PanelLeft size={16} />
        </button>

        {editingTitle ? (
          <input
            autoFocus
            value={titleDraft}
            onChange={(e) => setTitleDraft(e.target.value)}
            onBlur={commitTitle}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === 'Enter') commitTitle();
              if (e.key === 'Escape') setEditingTitle(false);
            }}
            className="input-flat h-9 max-w-60 px-3 text-[14px] font-medium"
          />
        ) : (
          <button
            onClick={() => {
              setTitleDraft(meeting.title);
              setEditingMeetingId(meeting.id);
              setEditingTitle(true);
            }}
            title={meeting.title}
            className="tactile min-w-0 max-w-[220px] truncate rounded-[10px] bg-transparent px-2 py-1.5 text-left text-[14px] font-semibold hover:bg-[var(--surface)]"
            style={{ color: 'var(--ink-primary)' }}
          >
            {meeting.title}
          </button>
        )}
        {otherRecording && (
          <button
            onClick={() => selectMeeting(otherRecording.id)}
            title={`「${otherRecording.title}」正在后台录音，点击快速切回`}
            className="tactile inline-flex h-7 shrink-0 items-center gap-1.5 rounded-[9px] px-2 text-[11.5px] font-medium"
            style={{ background: 'var(--wrong-fill)', color: 'var(--wrong-ink)' }}
          >
            <span className="recording-dot h-1.5 w-1.5 rounded-full" style={{ background: 'var(--wrong-badge)' }} />
            <span>后台录音中 · 返回</span>
          </button>
        )}
      </div>

      {/* Center: Minimalist Record + Source + Meter */}
      <div className="flex shrink-0 items-center gap-2">
        {!isRecording && !isPaused ? (
          <button
            disabled={busyRecord}
            onClick={handleStart}
            className="tactile btn-cta inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[12px] px-3.5 text-[13px] font-medium"
          >
            <Mic size={14} className="shrink-0" />
            <span>录音</span>
          </button>
        ) : (
          <div className="flex shrink-0 items-center gap-1.5">
            <span
              className="inline-flex h-9 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-[12px] px-3 text-[13px] font-medium"
              style={{
                background: 'var(--wrong-fill)',
                color: 'var(--wrong-ink)',
              }}
            >
              <span
                className={`h-2 w-2 rounded-full ${isRecording ? 'recording-dot' : ''}`}
                style={{ background: 'var(--wrong-badge)' }}
              />
              {isPaused ? '暂停' : '录音中'}
            </span>
            <button
              disabled={busyRecord}
              onClick={handlePauseResume}
              className="tactile btn-surface inline-flex h-9 shrink-0 items-center gap-1 rounded-[12px] px-3 text-[13px] font-medium"
            >
              {isPaused ? <Play size={13} /> : <Pause size={13} />}
              <span>{isPaused ? '继续' : '暂停'}</span>
            </button>
            <button
              disabled={busyRecord}
              onClick={handleStop}
              className="tactile icon-btn shrink-0"
              title="停止"
              style={{ background: 'var(--wrong-fill)', color: 'var(--wrong-ink)' }}
            >
              <Square size={12} fill="currentColor" />
            </button>
          </div>
        )}

        {/* Audio Source Picker */}
        <div className="relative shrink-0" ref={popRef}>
          <button
            onClick={() => setShowAudioPopover((v) => !v)}
            className="tactile btn-surface inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[12px] px-3 text-[13px] font-medium"
          >
            {audioMode === 'mic' ? (
              <Mic size={14} className="shrink-0" style={{ color: 'var(--ink-secondary)' }} />
            ) : audioMode === 'system' ? (
              <Volume2 size={14} className="shrink-0" style={{ color: 'var(--ink-secondary)' }} />
            ) : (
              <Headphones size={14} className="shrink-0" style={{ color: 'var(--ink-secondary)' }} />
            )}
            <span>{MODE_LABELS[audioMode]}</span>
            <ChevronDown size={13} className="shrink-0" style={{ color: 'var(--ink-muted)' }} />
          </button>

          {showAudioPopover && (
            <div
              className="animate-popover shadow-desktop absolute left-0 top-11 z-40 w-72 rounded-[18px] p-3.5"
              style={{ background: 'var(--bg-canvas)' }}
            >
              <div className="mb-3 flex items-center justify-between">
                <span className="text-[13px] font-semibold">音频源</span>
                <button
                  disabled={refreshingDevices}
                  onClick={handleRefreshDevices}
                  className="tactile rounded-[8px] bg-transparent p-1 text-[11px] hover:bg-[var(--surface)]"
                  style={{ color: 'var(--ink-muted)' }}
                >
                  <RefreshCw size={12} className={refreshingDevices ? 'animate-spin' : ''} />
                </button>
              </div>

              <div
                className="mb-2 grid grid-cols-3 gap-1 rounded-[12px] p-1"
                style={{ background: 'var(--surface)' }}
              >
                {(['dual', 'system', 'mic'] as AudioMode[]).map((m) => (
                  <button
                    key={m}
                    disabled={audioLocked}
                    onClick={() => setAudioMode(m)}
                    className={`tactile rounded-[9px] py-1.5 text-[12.5px] font-medium ${
                      audioMode === m ? 'shadow-nav-pill' : ''
                    }`}
                    style={{
                      background: audioMode === m ? 'var(--bg-canvas)' : 'transparent',
                      color: audioMode === m ? 'var(--ink-primary)' : 'var(--ink-secondary)',
                    }}
                  >
                    {MODE_LABELS[m]}
                  </button>
                ))}
              </div>
              <p className="mb-3 px-0.5 text-[11px] leading-snug" style={{ color: 'var(--ink-muted)' }}>
                {MODE_HINTS[audioMode]}
              </p>

              {(audioMode === 'mic' || audioMode === 'dual') && (
                <div className="mb-2.5">
                  <label className="mb-1 block text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                    麦克风
                  </label>
                  <SelectPicker
                    disabled={audioLocked}
                    value={micIdx ?? ''}
                    onChange={(v) => setMicIdx(v === '' ? null : Number(v))}
                    options={(audioDevices?.microphones || []).map((d) => ({
                      value: d.index,
                      label: d.name,
                    }))}
                    placeholder="默认麦克风"
                    className="w-full"
                    menuClassName="w-full"
                  />
                </div>
              )}

              {(audioMode === 'system' || audioMode === 'dual') && (
                <div className="mb-2.5">
                  <label className="mb-1 block text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                    系统声音
                  </label>
                  <SelectPicker
                    disabled={audioLocked}
                    value={sysIdx ?? ''}
                    onChange={(v) => setSysIdx(v === '' ? null : Number(v))}
                    options={(audioDevices?.loopbacks || []).map((d) => ({
                      value: d.index,
                      label: d.name,
                    }))}
                    placeholder="默认系统声音"
                    className="w-full"
                    menuClassName="w-full"
                  />
                </div>
              )}

              {audioMode === 'dual' && (
                <label
                  className="mt-2 flex cursor-pointer items-center justify-between rounded-[12px] px-3 py-2 text-[12.5px]"
                  style={{ background: 'var(--surface)' }}
                >
                  <span style={{ color: 'var(--ink-primary)' }}>外放防回声</span>
                  <input
                    type="checkbox"
                    checked={echoGuard}
                    onChange={(e) => handleToggleEcho(e.target.checked)}
                    className="accent-[var(--selected-badge)]"
                  />
                </label>
              )}
            </div>
          )}
        </div>

        {/* Minimal Audio Meter + always-visible WS/STT status dot */}
        <div
          className="flex h-9 shrink-0 items-center gap-2 rounded-[12px] px-2.5"
          style={{ background: 'var(--surface)' }}
          title={sttDetail || statusTitle}
        >
          <div className="hidden items-center gap-2.5 lg:flex">
            <LiveAudioMeters audioMode={audioMode} isRecording={isRecording} />
          </div>
          <span
            className="h-2 w-2 shrink-0 rounded-full"
            style={{ background: dotColor }}
          />
          {(!wsConnected || sttValues.some((v) => v === 'error')) && (
            <span
              className="text-[11px] font-medium"
              style={{ color: !wsConnected ? 'var(--missed-ink)' : 'var(--wrong-ink)' }}
            >
              {statusTitle}
            </span>
          )}
        </div>
      </div>

      {/* Right: Context + Chat + Theme + Settings */}
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          onClick={() => toggleContextDrawer()}
          className="tactile inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[12px] px-3 text-[13px] font-medium"
          style={{
            background: showContextDrawer ? 'var(--selected-fill)' : 'var(--surface)',
            color: showContextDrawer ? 'var(--selected-ink)' : 'var(--ink-primary)',
          }}
        >
          <BookOpen size={14} className="shrink-0" />
          <span>资料</span>
          {docTotal > 0 && (
            <span
              className="font-mono-meta rounded-[6px] px-1.5 py-0.5 text-[10px]"
              style={{ background: 'var(--bg-canvas)', color: 'var(--ink-secondary)' }}
            >
              {docTotal}
            </span>
          )}
        </button>

        <button
          onClick={() => toggleChatColumn()}
          className="tactile inline-flex h-9 shrink-0 items-center gap-1.5 rounded-[12px] px-3 text-[13px] font-medium"
          style={{
            background: showChatColumn ? 'var(--selected-fill)' : 'var(--surface)',
            color: showChatColumn ? 'var(--selected-ink)' : 'var(--ink-primary)',
          }}
        >
          <MessageSquare size={14} className="shrink-0" />
          <span>对话</span>
        </button>

        <button
          onClick={handleToggleTheme}
          title="主题"
          className="tactile btn-surface icon-btn"
        >
          {settings?.theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}
        </button>

        <button
          onClick={() => toggleSettings(true)}
          title="设置"
          className="tactile btn-surface icon-btn"
        >
          <Settings size={16} />
        </button>
      </div>
    </header>
  );
};
