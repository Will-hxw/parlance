import type {
  AdvisorCard,
  AppSettings,
  AudioDeviceList,
  AudioMode,
  ContextDoc,
  DebugLogEntry,
  GlossaryTerm,
  LiveDigest,
  Meeting,
  MeetingSnapshot,
  Speaker,
  SpeakerRole,
  Utterance,
} from '../types/meeting';

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    const raw = await res.text().catch(() => '');
    if (raw) {
      try {
        const body = JSON.parse(raw);
        detail = body?.detail || body?.message || raw;
      } catch {
        detail = raw.slice(0, 240);
      }
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

async function readSSEStream(
  res: Response,
  onEvent: (evt: { type: string; [key: string]: unknown }) => void
): Promise<void> {
  if (!res.body) return;
  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatchBlock = (block: string) => {
    const dataLines = block
      .split(/\r?\n/)
      .filter((l) => l.startsWith('data:'))
      .map((l) => l.slice(5).trim());
    if (dataLines.length === 0) return;
    try {
      onEvent(JSON.parse(dataLines.join('\n')));
    } catch {
      // ignore malformed chunk
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() || '';
      for (const block of parts) {
        dispatchBlock(block);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) {
      dispatchBlock(buffer);
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }
}

async function downloadFileFromApi(
  url: string,
  method: 'GET' | 'POST',
  fallbackFilename: string,
  errorPrefix: string
): Promise<void> {
  const res = await fetch(url, { method });
  if (!res.ok) {
    let msg = `${errorPrefix} (HTTP ${res.status})`;
    const raw = await res.text().catch(() => '');
    if (raw) {
      try {
        const errJson = JSON.parse(raw);
        if (errJson?.detail) msg = String(errJson.detail);
      } catch {
        msg = raw.slice(0, 200);
      }
    }
    throw new Error(msg);
  }
  const cd = res.headers.get('content-disposition') || '';
  let filename = fallbackFilename;
  const utf8Match = cd.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    try {
      filename = decodeURIComponent(utf8Match[1]);
    } catch {
      // fallback
    }
  }
  const blob = await res.blob();
  const objUrl = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  try {
    a.href = objUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
  } finally {
    a.remove();
    window.setTimeout(() => window.URL.revokeObjectURL(objUrl), 10000);
  }
}

export const api = {
  // Audio
  listAudioDevices: () => request<AudioDeviceList>('/api/audio/devices'),

  // Meetings
  listMeetings: () => request<{ meetings: Meeting[] }>('/api/meetings'),
  createMeeting: (body: Partial<Meeting> = {}) =>
    request<{ meeting: Meeting }>('/api/meetings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  getSnapshot: (id: string) => request<MeetingSnapshot>(`/api/meetings/${id}`),
  updateMeeting: (id: string, body: Partial<Meeting>) =>
    request<{ meeting: Meeting }>(`/api/meetings/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  deleteMeeting: (id: string) =>
    request<{ ok: boolean }>(`/api/meetings/${id}`, { method: 'DELETE' }),

  // Recording controls
  startRecording: (
    id: string,
    payload: {
      mode: AudioMode;
      mic_device_index: number | null;
      system_device_index: number | null;
      echo_guard_enabled: boolean;
    }
  ) =>
    request<{ ok: boolean; meeting: Meeting; active_devices: Record<string, string> }>(
      `/api/meetings/${id}/recording/start`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),
  pauseRecording: (id: string) =>
    request<{ ok: boolean; meeting: Meeting }>(`/api/meetings/${id}/recording/pause`, {
      method: 'POST',
    }),
  resumeRecording: (id: string) =>
    request<{ ok: boolean; meeting: Meeting }>(`/api/meetings/${id}/recording/resume`, {
      method: 'POST',
    }),
  stopRecording: (id: string) =>
    request<{ ok: boolean; meeting: Meeting }>(`/api/meetings/${id}/recording/stop`, {
      method: 'POST',
    }),
  toggleEchoGuard: (id: string, enabled: boolean) =>
    request<{ ok: boolean; echo_guard_enabled: boolean }>(
      `/api/meetings/${id}/recording/echo-guard`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      }
    ),

  // Speakers & Utterances
  updateSpeaker: (
    speakerId: string,
    payload: { display_name?: string; role?: SpeakerRole; color_token?: string }
  ) =>
    request<{ speaker: Speaker }>(`/api/speakers/${speakerId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  updateUtterance: (
    utteranceId: string,
    payload: {
      speaker_id?: string;
      corrected_text?: string;
      semantic_translation?: string;
      is_starred?: boolean;
    }
  ) =>
    request<{ utterance: Utterance }>(`/api/utterances/${utteranceId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  mergeSpeaker: (sourceSpeakerId: string, targetSpeakerId: string) =>
    request<{ ok: boolean; speaker: Speaker; snapshot: MeetingSnapshot }>(
      `/api/speakers/${sourceSpeakerId}/merge`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_speaker_id: targetSpeakerId }),
      }
    ),
  retryRefine: (utteranceId: string) =>
    request<{ utterance: Utterance }>(`/api/utterances/${utteranceId}/retry-refine`, {
      method: 'POST',
    }),
  relistenUtterance: (utteranceId: string) =>
    request<{ utterance: Utterance }>(`/api/utterances/${utteranceId}/relisten`, {
      method: 'POST',
    }),

  // Rehearsal & Audio Import
  startRehearsal: (id: string) =>
    request<{ started: boolean; snapshot: MeetingSnapshot }>(
      `/api/meetings/${id}/rehearsal/start`,
      { method: 'POST' }
    ),
  importAudioFile: (id: string, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<{ ok: boolean; imported_utterances: number; duration_sec: number }>(
      `/api/meetings/${id}/import-audio`,
      { method: 'POST', body: fd }
    );
  },

  // Context Hub
  uploadDoc: (id: string, file: File) => {
    const fd = new FormData();
    fd.append('file', file);
    return request<{ doc: ContextDoc; chunks_indexed: number }>(
      `/api/meetings/${id}/docs/upload`,
      { method: 'POST', body: fd }
    );
  },
  pasteImage: (
    id: string,
    payload: { data_uri: string; filename?: string; add_to_context?: boolean }
  ) =>
    request<{ image_path: string; image_url: string; thumb_url: string; doc: ContextDoc | null }>(
      `/api/meetings/${id}/docs/paste-image`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),
  deleteDoc: (docId: string) =>
    request<{ ok: boolean }>(`/api/docs/${docId}`, { method: 'DELETE' }),
  extractContext: (id: string) =>
    request<{
      background_summary: string;
      domain: string;
      glossary: { source_term: string; target_term: string; note: string }[];
    }>(`/api/meetings/${id}/context/extract`, { method: 'POST' }),
  applyExtractedContext: (
    id: string,
    payload: {
      background_summary: string;
      domain: string;
      glossary: { source_term: string; target_term: string; note: string }[];
    }
  ) =>
    request<{ meeting: Meeting; glossary: GlossaryTerm[] }>(
      `/api/meetings/${id}/context/apply-extracted`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),
  importContextJson: (
    id: string,
    payload: {
      title?: string;
      topic?: string;
      domain?: string;
      goal?: string;
      user_stance?: string;
      background_summary?: string;
      glossary?: { source_term: string; target_term: string; note: string; enabled?: boolean }[];
    }
  ) =>
    request<{ meeting: Meeting; glossary: GlossaryTerm[]; added_glossary_count: number }>(
      `/api/meetings/${id}/context/import-json`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }
    ),

  // Glossary
  addGlossary: (id: string, payload: { source_term: string; target_term: string; note: string }) =>
    request<{ term: GlossaryTerm }>(`/api/meetings/${id}/glossary`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  batchAddGlossary: (id: string, raw_lines: string) =>
    request<{ added_count: number; glossary: GlossaryTerm[] }>(
      `/api/meetings/${id}/glossary/batch`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ raw_lines }),
      }
    ),
  updateGlossary: (termId: string, payload: Partial<GlossaryTerm>) =>
    request<{ term: GlossaryTerm }>(`/api/glossary/${termId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  deleteGlossary: (termId: string) =>
    request<{ ok: boolean }>(`/api/glossary/${termId}`, { method: 'DELETE' }),

  // Advisor, Digest, Review, Export
  triggerAdvisor: (
    id: string,
    payload: { trigger_type?: string; utterance_ids?: string[]; action_hint?: string } = {}
  ) =>
    request<{ card: AdvisorCard }>(`/api/meetings/${id}/advisor/trigger`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  refreshDigest: (id: string) =>
    request<{ digest: LiveDigest }>(`/api/meetings/${id}/digest/refresh`, {
      method: 'POST',
    }),
  generateReview: (id: string) =>
    request<{ review_markdown: string }>(`/api/meetings/${id}/review/generate`, {
      method: 'POST',
    }),
  async streamReview(
    meetingId: string,
    onEvent: (evt: { type: string; [key: string]: unknown }) => void,
    signal?: AbortSignal
  ): Promise<void> {
    const res = await fetch(`/api/meetings/${meetingId}/review/stream`, {
      method: 'POST',
      signal,
    });
    if (!res.ok || !res.body) {
      const raw = await res.text().catch(() => '');
      throw new Error(raw || `生成复盘失败 (HTTP ${res.status})`);
    }
    await readSSEStream(res, onEvent);
  },
  async downloadArchiveZip(meetingId: string, filenameHint: string): Promise<{ reviewFallback: boolean }> {
    const safe = filenameHint.replace(/[\\/:*?"<>|]/g, '_').slice(0, 48) || 'meeting';
    const res = await fetch(`/api/meetings/${meetingId}/export/archive`, { method: 'POST' });
    if (!res.ok) {
      const raw = await res.text().catch(() => '');
      let msg = `打包导出失败 (HTTP ${res.status})`;
      if (raw) {
        try {
          msg = JSON.parse(raw)?.detail || msg;
        } catch {
          msg = raw.slice(0, 200);
        }
      }
      throw new Error(msg);
    }
    const reviewFallback = res.headers.get('X-Review-Fallback') === '1';
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename\*=UTF-8''([^;]+)/i);
    const name = m ? decodeURIComponent(m[1]) : `${safe}_会议档案.zip`;
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10000);
    return { reviewFallback };
  },
  async downloadMeetingAudio(meetingId: string, filenameHint: string): Promise<void> {
    const safe = filenameHint.replace(/[\\/:*?"<>|]/g, '_').slice(0, 48) || 'meeting';
    await downloadFileFromApi(
      `/api/meetings/${meetingId}/export/audio`,
      'GET',
      `${safe}_完整录音.mp3`,
      '导出录音失败'
    );
  },
  async downloadMeetingMarkdown(meetingId: string, filenameHint: string): Promise<void> {
    const safe = filenameHint.replace(/[\\/:*?"<>|]/g, '_').slice(0, 48) || 'meeting';
    await downloadFileFromApi(
      `/api/meetings/${meetingId}/export?format=md`,
      'GET',
      `${safe}.md`,
      '导出 Markdown 失败'
    );
  },

  // Streaming copilot chat over SSE
  async streamChat(
    meetingId: string,
    payload: { content: string; image_path?: string; quoted_utterance_id?: string },
    onEvent: (evt: { type: string; [key: string]: unknown }) => void,
    signal?: AbortSignal
  ): Promise<void> {
    const res = await fetch(`/api/meetings/${meetingId}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal,
    });
    if (!res.ok || !res.body) {
      const raw = await res.text().catch(() => '');
      let msg = `发送失败 (HTTP ${res.status})`;
      if (raw) {
        try {
          msg = JSON.parse(raw)?.detail || msg;
        } catch {
          msg = raw.slice(0, 200);
        }
      }
      throw new Error(msg);
    }
    await readSSEStream(res, onEvent);
  },
  // Settings & diagnostics
  getSettings: () =>
    request<{
      settings: AppSettings;
      llm_presets: Record<string, unknown>[];
      stt_presets: Record<string, unknown>[];
    }>('/api/settings'),
  saveSettings: (payload: Partial<AppSettings>) =>
    request<{ ok: boolean; settings: AppSettings }>('/api/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  testLLM: (slot_name: string, override?: Record<string, unknown>, proxy_url?: string) =>
    request<{ ok: boolean; latency_ms?: number; message: string }>('/api/settings/test-llm', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slot_name, override, proxy_url }),
    }),
  testSTT: (override?: Record<string, unknown>, proxy_url?: string) =>
    request<{ ok: boolean; latency_ms?: number; message: string }>('/api/settings/test-stt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ override, proxy_url }),
    }),
  getDebugLogs: (limit = 200) =>
    request<{ logs: DebugLogEntry[] }>(`/api/debug/logs?limit=${limit}`),
  clearDebugLogs: () => request<{ ok: boolean }>('/api/debug/logs/clear', { method: 'POST' }),
};

export class MeetingWebSocketClient {
  private ws: WebSocket | null = null;
  private meetingId = '';
  private closed = false;
  private backoffMs = 1000;
  private reconnectTimer: number | null = null;
  private pingTimer: number | null = null;
  private pongWatchdog: number | null = null;
  private onMessage: (msg: Record<string, unknown>, sourceMeetingId: string) => void;
  private onStatus: (connected: boolean) => void;
  private handleOnline = () => {
    if (this.closed || !this.meetingId) return;
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) {
      this.backoffMs = 1000;
      if (this.reconnectTimer !== null) {
        clearTimeout(this.reconnectTimer);
        this.reconnectTimer = null;
      }
      this._open();
    }
  };

  constructor(
    onMessage: (msg: Record<string, unknown>, sourceMeetingId: string) => void,
    onStatus: (connected: boolean) => void
  ) {
    this.onMessage = onMessage;
    this.onStatus = onStatus;
  }

  connect(meetingId: string) {
    this.disconnect();
    this.meetingId = meetingId;
    this.closed = false;
    this.backoffMs = 1000;
    window.addEventListener('online', this.handleOnline);
    this._open();
  }

  private _clearPing() {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.pongWatchdog !== null) {
      clearTimeout(this.pongWatchdog);
      this.pongWatchdog = null;
    }
  }

  private _open() {
    if (this.closed || !this.meetingId) return;
    const boundMeetingId = this.meetingId;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${proto}//${window.location.host}/ws/meetings/${boundMeetingId}`;
    const ws = new WebSocket(url);
    this.ws = ws;

    ws.onopen = () => {
      if (this.ws !== ws || this.closed) return;
      this.backoffMs = 1000;
      this.onStatus(true);
      this._clearPing();
      this.pingTimer = window.setInterval(() => {
        if (this.ws === ws && ws.readyState === WebSocket.OPEN) {
          ws.send('ping');
          // Watchdog: close half-open zombie socket if no pong arrives within 10s
          if (this.pongWatchdog !== null) clearTimeout(this.pongWatchdog);
          this.pongWatchdog = window.setTimeout(() => {
            if (this.ws === ws) {
              try {
                ws.close();
              } catch {
                // ignore
              }
            }
          }, 10000);
        }
      }, 20000);
    };

    ws.onmessage = (ev) => {
      if (this.ws !== ws || this.closed) return;
      if (this.pongWatchdog !== null) {
        clearTimeout(this.pongWatchdog);
        this.pongWatchdog = null;
      }
      if (ev.data === 'pong') return;
      try {
        this.onMessage(JSON.parse(ev.data), boundMeetingId);
      } catch {
        // ignore non-json
      }
    };

    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.onStatus(false);
      this._clearPing();
      if (!this.closed) {
        if (this.reconnectTimer !== null) {
          clearTimeout(this.reconnectTimer);
        }
        this.reconnectTimer = window.setTimeout(() => this._open(), this.backoffMs);
        this.backoffMs = Math.min(10000, this.backoffMs * 2);
      }
    };

    ws.onerror = () => {
      if (this.ws !== ws) return;
      try {
        ws.close();
      } catch {
        // ignore
      }
    };
  }

  disconnect() {
    this.closed = true;
    window.removeEventListener('online', this.handleOnline);
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this._clearPing();
    if (this.ws) {
      const oldWs = this.ws;
      this.ws = null;
      oldWs.onopen = null;
      oldWs.onmessage = null;
      oldWs.onclose = null;
      oldWs.onerror = null;
      try {
        oldWs.close();
      } catch {
        // ignore
      }
    }
    this.onStatus(false);
  }
}
