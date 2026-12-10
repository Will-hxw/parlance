import { create } from 'zustand';
import { api } from '../api/client';
import type {
  AdvisorCard,
  AppSettings,
  AudioDeviceList,
  ChatMessage,
  ContextDoc,
  DraftUtterance,
  GlossaryTerm,
  LiveDigest,
  Meeting,
  MeetingSnapshot,
  Speaker,
  Utterance,
} from '../types/meeting';

export interface ToastItem {
  id: string;
  level: 'info' | 'warning' | 'error';
  message: string;
}

interface MeetingStoreState {
  // App-wide
  meetings: Meeting[];
  activeMeetingId: string | null;
  switchingToId: string | null;
  settings: AppSettings | null;
  llmPresets: Record<string, unknown>[];
  sttPresets: Record<string, unknown>[];
  audioDevices: AudioDeviceList | null;
  wsConnected: boolean;
  advisorBusyByMeeting: Record<string, boolean>;

  // Active meeting snapshot
  meeting: Meeting | null;
  speakers: Speaker[];
  utterances: Utterance[];
  drafts: Record<string, DraftUtterance>;
  docs: ContextDoc[];
  glossary: GlossaryTerm[];
  advisorCards: AdvisorCard[];
  latestDigest: LiveDigest | null;
  chatMessages: ChatMessage[];

  // Live telemetry
  micLevel: number;
  systemLevel: number;
  recordingSec: number;
  sttStatus: Record<string, string>;
  sttDetail: string;
  cacheHitRate: number;

  // UI toggles & interactions
  showHistory: boolean;
  showChatColumn: boolean;
  showContextDrawer: boolean;
  showSettings: boolean;
  showDebugDrawer: boolean;
  advisorTab: 'advisor' | 'digest' | 'review';
  quotedUtteranceId: string | null;
  highlightedUtteranceId: string | null;
  highlightNonce: number;
  toasts: ToastItem[];

  // Actions
  initApp: () => Promise<void>;
  refreshMeetings: () => Promise<void>;
  refreshAudioDevices: () => Promise<void>;
  selectMeeting: (id: string) => Promise<void>;
  createAndSelectMeeting: () => Promise<Meeting>;
  deleteMeetingById: (id: string) => Promise<void>;
  applySnapshot: (snap: MeetingSnapshot, opts?: { fromStateSync?: boolean }) => void;
  handleWsEvent: (evt: Record<string, unknown>, sourceMeetingId?: string) => void;
  setWsConnected: (connected: boolean) => void;
  setAdvisorBusy: (meetingId: string, busy: boolean) => void;
  setSettings: (settings: AppSettings) => void;
  setMeeting: (m: Meeting) => void;
  upsertSpeaker: (sp: Speaker) => void;
  upsertUtterance: (u: Utterance) => void;
  setDocs: (docs: ContextDoc[], meetingId?: string) => void;
  setGlossary: (glossary: GlossaryTerm[], meetingId?: string) => void;
  prependAdvisorCard: (card: AdvisorCard) => void;
  setLatestDigest: (digest: LiveDigest) => void;
  appendChatMessage: (msg: ChatMessage) => void;
  setQuotedUtteranceId: (id: string | null) => void;
  highlightUtterance: (id: string | null) => void;
  jumpToTimeMs: (ms: number) => void;
  setAdvisorTab: (tab: 'advisor' | 'digest' | 'review') => void;
  toggleHistory: (v?: boolean) => void;
  toggleChatColumn: (v?: boolean) => void;
  toggleContextDrawer: (v?: boolean) => void;
  toggleSettings: (v?: boolean) => void;
  toggleDebugDrawer: (v?: boolean) => void;
  pushToast: (level: 'info' | 'warning' | 'error', message: string) => void;
  dismissToast: (id: string) => void;
}

let _initPromise: Promise<void> | null = null;
let _selectSeq = 0;
let _highlightTimer: number | null = null;

export const useMeetingStore = create<MeetingStoreState>((set, get) => ({
  meetings: [],
  activeMeetingId: null,
  switchingToId: null,
  settings: null,
  llmPresets: [],
  sttPresets: [],
  audioDevices: null,
  wsConnected: false,
  advisorBusyByMeeting: {},

  meeting: null,
  speakers: [],
  utterances: [],
  drafts: {},
  docs: [],
  glossary: [],
  advisorCards: [],
  latestDigest: null,
  chatMessages: [],

  micLevel: 0,
  systemLevel: 0,
  recordingSec: 0,
  sttStatus: {},
  sttDetail: '',
  cacheHitRate: 0,

  showHistory: false,
  showChatColumn: window.localStorage.getItem('meeting_ai_show_chat') !== '0',
  showContextDrawer: false,
  showSettings: false,
  showDebugDrawer: false,
  advisorTab: 'advisor',
  quotedUtteranceId: null,
  highlightedUtteranceId: null,
  highlightNonce: 0,
  toasts: [],

  initApp: async () => {
    if (_initPromise) return _initPromise;
    _initPromise = (async () => {
      try {
        const [settingsRes, devicesRes, listRes] = await Promise.all([
          api.getSettings(),
          api.listAudioDevices(),
          api.listMeetings(),
        ]);
        document.documentElement.setAttribute('data-theme', settingsRes.settings.theme || 'paper');
        set({
          settings: settingsRes.settings,
          llmPresets: settingsRes.llm_presets,
          sttPresets: settingsRes.stt_presets,
          audioDevices: devicesRes,
          meetings: listRes.meetings,
        });

        const savedId = window.localStorage.getItem('meeting_ai_active_id');
        const target =
          listRes.meetings.find((m) => m.id === savedId) || listRes.meetings[0] || null;
        if (target) {
          await get().selectMeeting(target.id);
        } else {
          await get().createAndSelectMeeting();
        }
      } catch (err) {
        _initPromise = null;
        get().pushToast('error', `初始化失败：${(err as Error).message}`);
      }
    })();
    return _initPromise;
  },

  refreshMeetings: async () => {
    const res = await api.listMeetings();
    set({ meetings: res.meetings });
  },

  refreshAudioDevices: async () => {
    const devices = await api.listAudioDevices();
    set({ audioDevices: devices });
  },

  selectMeeting: async (id: string) => {
    const seq = ++_selectSeq;
    set({ switchingToId: id });
    if (get().activeMeetingId && get().activeMeetingId !== id) {
      // Immediately clear live drafts/meters so stale text never flashes while loading target meeting
      set({ drafts: {}, micLevel: 0, systemLevel: 0 });
    }
    try {
      const snap = await api.getSnapshot(id);
      if (seq !== _selectSeq) return; // stale response from an earlier click
      window.localStorage.setItem('meeting_ai_active_id', id);
      get().applySnapshot(snap);
    } finally {
      if (seq === _selectSeq) {
        set({ switchingToId: null });
      }
    }
  },

  createAndSelectMeeting: async () => {
    const prefs = get().settings?.audio;
    const res = await api.createMeeting({
      audio_mode: prefs?.default_mode || 'dual',
      echo_guard_enabled: prefs?.echo_guard_enabled || false,
    });
    await get().refreshMeetings();
    await get().selectMeeting(res.meeting.id);
    return res.meeting;
  },

  deleteMeetingById: async (id: string) => {
    await api.deleteMeeting(id);
    await get().refreshMeetings();
    const list = get().meetings;
    if (get().activeMeetingId === id) {
      if (list.length > 0) {
        await get().selectMeeting(list[0].id);
      } else {
        await get().createAndSelectMeeting();
      }
    }
  },

  applySnapshot: (snap: MeetingSnapshot, opts?: { fromStateSync?: boolean }) => {
    const prevId = get().activeMeetingId;
    const switched = prevId !== snap.meeting.id;
    const shouldClearLive =
      switched || Boolean(opts?.fromStateSync) || snap.meeting.status !== 'recording';
    const isRecording = snap.meeting.status === 'recording';
    set((s) => ({
      activeMeetingId: snap.meeting.id,
      meeting: snap.meeting,
      meetings: s.meetings.map((x) => (x.id === snap.meeting.id ? { ...x, ...snap.meeting } : x)),
      speakers: snap.speakers,
      utterances: snap.utterances,
      drafts: shouldClearLive ? {} : s.drafts,
      docs: snap.docs,
      glossary: snap.glossary,
      advisorCards: snap.advisor_cards,
      latestDigest: snap.latest_digest,
      chatMessages: snap.chat_messages,
      recordingSec: snap.meeting.duration_sec || 0,
      quotedUtteranceId: switched ? null : s.quotedUtteranceId,
      ...(!isRecording
        ? {
            micLevel: 0,
            systemLevel: 0,
            sttStatus: {},
            sttDetail: '',
          }
        : {}),
      ...(switched
        ? {
            micLevel: 0,
            systemLevel: 0,
            sttStatus: {},
            sttDetail: '',
            cacheHitRate: 0,
            highlightedUtteranceId: null,
          }
        : {}),
    }));
  },

  handleWsEvent: (evt: Record<string, unknown>, sourceMeetingId?: string) => {
    const { activeMeetingId: activeId, switchingToId } = get();
    // Drop stale WS events from previous meeting while switching to another meeting
    if (switchingToId && sourceMeetingId && sourceMeetingId !== switchingToId) {
      return;
    }
    if (sourceMeetingId && activeId && sourceMeetingId !== activeId) {
      return;
    }
    const payloadMeetingId = typeof evt.meeting_id === 'string' ? evt.meeting_id : '';
    if (switchingToId && payloadMeetingId && payloadMeetingId !== switchingToId) {
      return;
    }
    if (payloadMeetingId && activeId && payloadMeetingId !== activeId) {
      return;
    }
    const type = String(evt.type || '');
    switch (type) {
      case 'state_sync':
        if (evt.snapshot) {
          const snap = evt.snapshot as MeetingSnapshot;
          if (!activeId || snap.meeting?.id === activeId) {
            get().applySnapshot(snap, { fromStateSync: true });
          }
        }
        break;
      case 'meeting_updated':
        if (evt.meeting) {
          const m = evt.meeting as Meeting;
          set((s) => ({
            meeting: s.activeMeetingId === m.id ? m : s.meeting,
            meetings: s.meetings.map((x) => (x.id === m.id ? { ...x, ...m } : x)),
          }));
        }
        break;
      case 'audio_levels': {
        const nextMic = Number(evt.mic_level || 0);
        const nextSys = Number(evt.system_level || 0);
        const cur = get();
        const nextSec = Number(evt.recording_sec ?? cur.recordingSec);
        if (
          cur.micLevel === nextMic &&
          cur.systemLevel === nextSys &&
          cur.recordingSec === nextSec
        ) {
          return;
        }
        set({
          micLevel: nextMic,
          systemLevel: nextSys,
          recordingSec: nextSec,
        });
        break;
      }
      case 'connection_status':
        set({
          sttStatus: (evt.channels as Record<string, string>) || {},
          sttDetail: String(evt.detail || ''),
        });
        break;
      case 'utterance_draft': {
        const ch = String(evt.channel || 'system');
        const text = String(evt.raw_text || '');
        const draftTrans = String(evt.draft_translation || '');
        set((s) => {
          const next = { ...s.drafts };
          if (!text) {
            delete next[ch];
          } else {
            next[ch] = {
              channel: ch as 'mic' | 'system',
              speaker_id: evt.speaker_id as string | undefined,
              raw_text: text,
              draft_translation: draftTrans,
              start_ms: Number(evt.start_ms || 0),
              language: String(evt.language || 'en'),
            };
          }
          return { drafts: next };
        });
        break;
      }
      case 'utterance_created':
      case 'utterance_updated':
        if (evt.speaker) {
          get().upsertSpeaker(evt.speaker as Speaker);
        }
        if (evt.utterance) {
          get().upsertUtterance(evt.utterance as Utterance);
        }
        break;
      case 'speaker_updated':
        if (evt.speaker) {
          get().upsertSpeaker(evt.speaker as Speaker);
        }
        break;
      case 'advisor_card_created':
        if (evt.card) {
          get().prependAdvisorCard(evt.card as AdvisorCard);
        }
        break;
      case 'digest_updated':
        if (evt.digest) {
          get().setLatestDigest(evt.digest as LiveDigest);
        }
        break;
      case 'cost_updated':
        set((s) => ({
          meeting: s.meeting
            ? { ...s.meeting, estimated_cost_usd: Number(evt.estimated_cost_usd ?? s.meeting.estimated_cost_usd) }
            : null,
          cacheHitRate:
            evt.cache_hit_rate !== undefined ? Number(evt.cache_hit_rate) : s.cacheHitRate,
        }));
        break;
      case 'system_notice':
        get().pushToast(
          (evt.level as 'info' | 'warning' | 'error') || 'info',
          String(evt.message || '')
        );
        break;
      default:
        break;
    }
  },

  setWsConnected: (wsConnected) => set({ wsConnected }),
  setAdvisorBusy: (meetingId, busy) =>
    set((s) => ({
      advisorBusyByMeeting: { ...s.advisorBusyByMeeting, [meetingId]: busy },
    })),
  setSettings: (settings) => {
    document.documentElement.setAttribute('data-theme', settings.theme || 'paper');
    set({ settings });
  },
  setMeeting: (meeting) =>
    set((s) => ({
      meeting: s.activeMeetingId === meeting.id ? meeting : s.meeting,
      meetings: s.meetings.map((x) => (x.id === meeting.id ? { ...x, ...meeting } : x)),
    })),

  upsertSpeaker: (sp) =>
    set((s) => {
      if (s.activeMeetingId && sp.meeting_id && sp.meeting_id !== s.activeMeetingId) return s;
      const exists = s.speakers.some((x) => x.id === sp.id);
      return {
        speakers: exists
          ? s.speakers.map((x) => (x.id === sp.id ? sp : x))
          : [...s.speakers, sp],
      };
    }),

  upsertUtterance: (u) =>
    set((s) => {
      if (s.activeMeetingId && u.meeting_id && u.meeting_id !== s.activeMeetingId) return s;
      const idx = s.utterances.findIndex((x) => x.id === u.id);
      if (idx >= 0) {
        const copy = s.utterances.slice();
        copy[idx] = u;
        return { utterances: copy };
      }
      const next = [...s.utterances, u].sort((a, b) => a.seq_no - b.seq_no);
      return { utterances: next };
    }),

  setDocs: (docs, meetingId) =>
    set((s) => {
      if (meetingId && s.activeMeetingId && meetingId !== s.activeMeetingId) return s;
      return { docs };
    }),
  setGlossary: (glossary, meetingId) =>
    set((s) => {
      if (meetingId && s.activeMeetingId && meetingId !== s.activeMeetingId) return s;
      return { glossary };
    }),
  prependAdvisorCard: (card) =>
    set((s) => {
      if (s.activeMeetingId && card.meeting_id && card.meeting_id !== s.activeMeetingId) return s;
      if (s.advisorCards.some((c) => c.id === card.id)) return s;
      return { advisorCards: [card, ...s.advisorCards] };
    }),
  setLatestDigest: (latestDigest) =>
    set((s) => {
      if (s.activeMeetingId && latestDigest.meeting_id && latestDigest.meeting_id !== s.activeMeetingId) {
        return s;
      }
      return { latestDigest };
    }),
  appendChatMessage: (msg) =>
    set((s) => {
      if (s.activeMeetingId && msg.meeting_id && msg.meeting_id !== s.activeMeetingId) return s;
      if (s.chatMessages.some((m) => m.id === msg.id)) return s;
      return { chatMessages: [...s.chatMessages, msg] };
    }),
  setQuotedUtteranceId: (quotedUtteranceId) =>
    set((s) => {
      const nextShow = quotedUtteranceId ? true : s.showChatColumn;
      if (quotedUtteranceId) window.localStorage.setItem('meeting_ai_show_chat', '1');
      return {
        quotedUtteranceId,
        showChatColumn: nextShow,
      };
    }),
  highlightUtterance: (id) => {
    if (_highlightTimer !== null) {
      clearTimeout(_highlightTimer);
      _highlightTimer = null;
    }
    set((s) => ({ highlightedUtteranceId: id, highlightNonce: s.highlightNonce + 1 }));
    if (id) {
      _highlightTimer = window.setTimeout(() => {
        _highlightTimer = null;
        if (get().highlightedUtteranceId === id) {
          set({ highlightedUtteranceId: null });
        }
      }, 2600);
    }
  },
  jumpToTimeMs: (ms: number) => {
    const list = get().utterances;
    if (!list.length) return;
    const targetSec = Math.max(0, Math.floor(ms / 1000));
    // 1) Prefer exact second match on start_ms (prevents 1s truncation jumping to end of prior utterance)
    const exact = list.find((u) => Math.floor(u.start_ms / 1000) === targetSec);
    if (exact) {
      get().highlightUtterance(exact.id);
      return;
    }
    // 2) Next prefer utterance whose span strictly contains ms
    const inside = list.find(
      (u) => ms >= u.start_ms && ms <= Math.max(u.end_ms, u.start_ms + 1200)
    );
    if (inside) {
      get().highlightUtterance(inside.id);
      return;
    }
    // 3) Fallback to nearest start_ms
    let best = list[0];
    let bestDist = Infinity;
    for (const u of list) {
      const dist = Math.abs(u.start_ms - ms);
      if (dist < bestDist) {
        bestDist = dist;
        best = u;
      }
    }
    if (best) get().highlightUtterance(best.id);
  },
  setAdvisorTab: (advisorTab) => set({ advisorTab }),
  toggleHistory: (v) => set((s) => ({ showHistory: v ?? !s.showHistory })),
  toggleChatColumn: (v) =>
    set((s) => {
      const next = v ?? !s.showChatColumn;
      window.localStorage.setItem('meeting_ai_show_chat', next ? '1' : '0');
      return { showChatColumn: next };
    }),
  toggleContextDrawer: (v) => set((s) => ({ showContextDrawer: v ?? !s.showContextDrawer })),
  toggleSettings: (v) => set((s) => ({ showSettings: v ?? !s.showSettings })),
  toggleDebugDrawer: (v) => set((s) => ({ showDebugDrawer: v ?? !s.showDebugDrawer })),

  pushToast: (level, message) => {
    if (!message) return;
    if (get().toasts.some((t) => t.message === message)) return;
    const id = `${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    set((s) => ({ toasts: [...s.toasts.slice(-3), { id, level, message }] }));
    window.setTimeout(() => get().dismissToast(id), 5200);
  },
  dismissToast: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}));
