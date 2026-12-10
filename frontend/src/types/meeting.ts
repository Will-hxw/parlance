export type AudioMode = 'mic' | 'system' | 'dual';
export type SpeakerRole = 'expert' | 'self' | 'team' | 'other';
export type UtteranceStatus = 'queued' | 'refining' | 'refined' | 'failed' | 'relistening';

export interface Meeting {
  id: string;
  title: string;
  topic: string;
  domain: string;
  goal: string;
  user_stance: string;
  background_summary: string;
  status: 'idle' | 'recording' | 'paused' | 'ended';
  audio_mode: AudioMode;
  echo_guard_enabled: boolean;
  started_at?: string | null;
  ended_at?: string | null;
  duration_sec: number;
  estimated_cost_usd: number;
  review_markdown: string;
  created_at: string;
  updated_at: string;
  utterance_count?: number;
  speaker_count?: number;
}

export interface Speaker {
  id: string;
  meeting_id: string;
  channel: 'mic' | 'system';
  raw_label: string;
  display_name: string;
  role: SpeakerRole;
  color_token: string;
  created_at: string;
}

export interface Utterance {
  id: string;
  meeting_id: string;
  seq_no: number;
  speaker_id: string;
  channel: 'mic' | 'system';
  start_ms: number;
  end_ms: number;
  language: 'en' | 'zh' | 'mixed';
  raw_asr_text: string;
  corrected_text: string;
  has_correction: boolean;
  correction_reason: string;
  audio_verified: boolean;
  audio_note: string;
  draft_translation: string;
  semantic_translation: string;
  status: UtteranceStatus;
  error_message: string;
  is_starred: boolean;
  user_edited: boolean;
  created_at: string;
  updated_at: string;
}

export interface ContextDoc {
  id: string;
  meeting_id: string;
  filename: string;
  doc_type: 'pdf' | 'docx' | 'md' | 'txt' | 'image';
  file_path: string;
  thumb_path: string;
  file_size_bytes: number;
  raw_text: string;
  ai_summary: string;
  parse_status: string;
  error_message: string;
  created_at: string;
}

export interface GlossaryTerm {
  id: string;
  meeting_id: string;
  source_term: string;
  target_term: string;
  note: string;
  source: 'manual' | 'ai_extracted';
  enabled: boolean;
}

export interface AdvisorTopicSection {
  title: string;
  time_range?: string;
  start_ms?: number;
  tldr: string;
  logic_points?: string[];
  questions?: AdvisorQuestion[];
  subtext_and_risks?: string[];
}

export interface AdvisorQuestion {
  kind?: 'unclear' | 'risk' | 'contradiction' | 'followup';
  angle_zh: string;
  ask_zh?: string;
  speakable_en?: string;
}

export interface AdvisorCard {
  id: string;
  meeting_id: string;
  trigger_type: string;
  source_utterance_ids: string[];
  range_start_ms?: number | null;
  range_end_ms?: number | null;
  last_utterance_seq?: number;
  topic_tag: string;
  insight_zh: string;
  sections?: AdvisorTopicSection[];
  gaps_and_advice?: string[];
  is_v2?: boolean;
  questions: AdvisorQuestion[];
  perspective_zh: string;
  created_at: string;
}

export interface DigestNode {
  point: string;
  details?: string[];
  tag?: '' | 'core' | 'decision' | 'risk' | 'tension' | 'metric';
}

export interface DigestStagePoint {
  id?: string;
  topic_index?: number;
  status?: 'active' | 'concluded' | 'revisited';
  stage?: string;
  start_ms?: number;
  title?: string;
  summary?: string;
  nodes?: DigestNode[];
  points?: string[];
  // Legacy fallback fields
  speaker?: string;
  point?: string;
}

export interface LiveDigest {
  id: string;
  meeting_id: string;
  version: number;
  last_utterance_seq: number;
  covered_end_ms?: number | null;
  current_topic: string;
  key_points: DigestStagePoint[];
  is_memory_tree?: boolean;
  anchors?: string[];
  refresh_status?: 'updated' | 'noise_filtered' | 'unchanged';
  filtered_noise_note?: string;
  consensus: string[];
  open_questions: string[];
  action_items: { owner: string; task: string; deadline: string }[];
  created_at: string;
}

export interface ChatMessage {
  id: string;
  meeting_id: string;
  role: 'user' | 'assistant';
  content: string;
  image_path?: string;
  quoted_utterance_id?: string;
  created_at: string;
}

export interface MeetingSnapshot {
  meeting: Meeting;
  speakers: Speaker[];
  utterances: Utterance[];
  docs: ContextDoc[];
  glossary: GlossaryTerm[];
  advisor_cards: AdvisorCard[];
  latest_digest: LiveDigest | null;
  chat_messages: ChatMessage[];
}

export interface AudioDevice {
  index: number;
  name: string;
  channels: number;
  sample_rate: number;
  is_default: boolean;
  tag: string;
  is_bluetooth_hfp: boolean;
}

export interface AudioDeviceList {
  available: boolean;
  error: string;
  microphones: AudioDevice[];
  loopbacks: AudioDevice[];
  default_mic_index: number | null;
  default_loopback_index: number | null;
}

export interface LLMSlotConfig {
  provider: string;
  protocol: 'openai' | 'gemini' | 'anthropic';
  base_url: string;
  api_key: string;
  has_api_key?: boolean;
  model: string;
  temperature: number;
  timeout_sec: number;
  max_tokens: number;
}

export interface AppSettings {
  theme: 'paper' | 'dark';
  proxy_url: string;
  stt: {
    provider: 'soniox' | 'assemblyai' | 'dashscope' | 'mock';
    api_key: string;
    has_api_key?: boolean;
    rt_model: string;
    async_model: string;
    language_hints: string[];
    enable_speaker_diarization: boolean;
    enable_endpoint_detection: boolean;
    ws_url_override: string;
    api_base_override: string;
  };
  llm_refine: LLMSlotConfig;
  llm_advisor: LLMSlotConfig;
  llm_vision: LLMSlotConfig;
  llm_audio: LLMSlotConfig;
  pipeline: {
    coalesce_sentence_pause_sec: number;
    coalesce_incomplete_pause_sec: number;
    coalesce_max_words: number;
    coalesce_max_chars: number;
    coalesce_max_duration_sec: number;
    refine_concurrency: number;
    refine_thinking?: boolean;
    advisor_auto_push: boolean;
    advisor_min_words: number;
    advisor_cooldown_sec: number;
    digest_interval_utterances: number;
    digest_interval_sec: number;
    vad_silence_hold_sec: number;
    vad_energy_threshold: number;
    timeline_order: 'original_first' | 'translation_first';
  };
  audio: {
    default_mode: AudioMode;
    mic_device_index: number | null;
    system_device_index: number | null;
    echo_guard_enabled: boolean;
    dual_independent_stt: boolean;
  };
}

export interface DraftUtterance {
  channel: 'mic' | 'system';
  speaker_id?: string;
  raw_text: string;
  draft_translation?: string;
  start_ms?: number;
  language?: string;
}

export interface DebugLogEntry {
  seq: number;
  ts: string;
  level: string;
  category: string;
  message: string;
}
