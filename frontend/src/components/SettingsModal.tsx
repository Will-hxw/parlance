import React, { useEffect, useRef, useState } from 'react';
import { CheckCircle2, Copy, Loader2, PlugZap, X, XCircle } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import type { AppSettings, LLMSlotConfig } from '../types/meeting';
import { SelectPicker } from './SelectPicker';

type SlotKey = 'llm_refine' | 'llm_advisor' | 'llm_vision' | 'llm_audio';
type DraftSlotConfig = LLMSlotConfig & { clone_key_from?: SlotKey };
type DraftSettings = Omit<AppSettings, SlotKey> & Record<SlotKey, DraftSlotConfig>;

const SLOT_META: { key: SlotKey; title: string; hint: string }[] = [
  { key: 'llm_refine', title: '1. 纠偏意译', hint: '左列实时顺句意译 · 推荐 deepseek-flash' },
  { key: 'llm_advisor', title: '2. 参谋复盘', hint: '中列参谋/脉络/复盘 · 推荐 deepseek-flash' },
  { key: 'llm_vision', title: '3. 对话与看图', hint: '右列全知对话与贴图 · 推荐 deepseek-flash' },
  { key: 'llm_audio', title: '4. 原声重听', hint: '单句 WAV 复核 · 推荐 qwen3.5-omni-plus' },
];

export const SettingsModal: React.FC = () => {
  const { settings, llmPresets, sttPresets, setSettings, toggleSettings, pushToast } =
    useMeetingStore(
      useShallow((s) => ({
        settings: s.settings,
        llmPresets: s.llmPresets,
        sttPresets: s.sttPresets,
        setSettings: s.setSettings,
        toggleSettings: s.toggleSettings,
        pushToast: s.pushToast,
      }))
    );

  const [draft, setDraft] = useState<DraftSettings | null>(null);
  const initializedRef = useRef(false);
  const [tab, setTab] = useState<'stt' | 'llm' | 'pipeline'>('stt');
  const [saving, setSaving] = useState(false);
  const [testResults, setTestResults] = useState<
    Record<string, { busy?: boolean; ok?: boolean; message?: string }>
  >({});

  useEffect(() => {
    if (settings && !initializedRef.current) {
      initializedRef.current = true;
      setDraft(JSON.parse(JSON.stringify(settings)));
    }
  }, [settings]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') toggleSettings(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [toggleSettings]);

  if (!draft) return null;

  const updateSlot = (slotKey: SlotKey, patch: Partial<DraftSlotConfig>) => {
    setDraft((prev) => {
      if (!prev) return prev;
      const nextSlot: DraftSlotConfig = { ...prev[slotKey], ...patch };
      if ('api_key' in patch && !('clone_key_from' in patch)) {
        delete nextSlot.clone_key_from;
      }
      return { ...prev, [slotKey]: nextSlot };
    });
  };

  const applyPresetToSlot = (slotKey: SlotKey, presetId: string) => {
    const p = llmPresets.find((x) => x.id === presetId) as
      | {
          id: string;
          name: string;
          protocol: 'openai' | 'gemini' | 'anthropic';
          base_url: string;
          models: string[];
        }
      | undefined;
    if (!p) return;
    const prevSlot = draft[slotKey];
    const providerChanged = prevSlot.provider !== p.id;
    const keyIsMasked = prevSlot.api_key.includes('****');
    updateSlot(slotKey, {
      provider: p.id,
      protocol: p.protocol,
      base_url: p.base_url,
      model: p.models[0] || '',
      // Clear stale masked key from the previous provider so users never accidentally send DeepSeek key to MiniMax!
      ...(providerChanged && keyIsMasked ? { api_key: '', has_api_key: false } : {}),
    });
    if (providerChanged && keyIsMasked) {
      pushToast('warning', `已切换为 ${p.name}，请填入该厂商的 API Key`);
    }
  };

  const cloneRefineToAdvisorAndVision = () => {
    const src = draft.llm_refine;
    const isMasked = src.api_key.includes('****');
    setDraft({
      ...draft,
      llm_advisor: {
        ...draft.llm_advisor,
        provider: src.provider,
        protocol: src.protocol,
        base_url: src.base_url,
        api_key: src.api_key,
        model: src.model,
        ...(isMasked ? { clone_key_from: 'llm_refine' as const } : {}),
      },
      llm_vision: {
        ...draft.llm_vision,
        provider: src.provider,
        protocol: src.protocol,
        base_url: src.base_url,
        api_key: src.api_key,
        model: src.model,
        ...(isMasked ? { clone_key_from: 'llm_refine' as const } : {}),
      },
    });
    pushToast('info', '已复用槽位 1 Key 到槽位 2 与槽位 3（点击保存生效）');
  };

  const handleTestSTT = async () => {
    setTestResults((r) => ({ ...r, stt: { busy: true } }));
    try {
      const res = await api.testSTT(
        draft.stt as unknown as Record<string, unknown>,
        draft.proxy_url
      );
      setTestResults((r) => ({ ...r, stt: { busy: false, ok: res.ok, message: res.message } }));
    } catch (err) {
      setTestResults((r) => ({
        ...r,
        stt: { busy: false, ok: false, message: (err as Error).message },
      }));
    }
  };

  const handleTestLLM = async (slotKey: SlotKey) => {
    setTestResults((r) => ({ ...r, [slotKey]: { busy: true } }));
    try {
      const res = await api.testLLM(
        slotKey,
        draft[slotKey] as unknown as Record<string, unknown>,
        draft.proxy_url
      );
      setTestResults((r) => ({
        ...r,
        [slotKey]: { busy: false, ok: res.ok, message: res.message },
      }));
    } catch (err) {
      setTestResults((r) => ({
        ...r,
        [slotKey]: { busy: false, ok: false, message: (err as Error).message },
      }));
    }
  };

  const handleSave = async () => {
    if (saving) return;
    setSaving(true);
    try {
      const clamp = (v: number, lo: number, hi: number, fallback: number) =>
        Number.isFinite(v) ? Math.max(lo, Math.min(hi, v)) : fallback;
      const sanitized = {
        ...draft,
        pipeline: {
          ...draft.pipeline,
          coalesce_sentence_pause_sec: clamp(draft.pipeline.coalesce_sentence_pause_sec, 0.6, 5, 1.1),
          coalesce_incomplete_pause_sec: clamp(draft.pipeline.coalesce_incomplete_pause_sec, 1.0, 6, 2.0),
          digest_interval_sec: clamp(Math.round(draft.pipeline.digest_interval_sec), 60, 1200, 300),
        },
      };
      const res = await api.saveSettings(sanitized);
      setSettings(res.settings);
      pushToast('info', '设置已保存');
      toggleSettings(false);
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'var(--scrim)', backdropFilter: 'blur(3px)' }}
      onClick={() => toggleSettings(false)}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="animate-popover shadow-desktop flex max-h-[86vh] w-full max-w-2xl flex-col overflow-hidden rounded-[24px]"
        style={{ background: 'var(--bg-canvas)' }}
      >
        {/* Header */}
        <div className="flex items-center justify-between px-6 pt-5 pb-3">
          <h2 className="text-[16px] font-semibold">设置</h2>
          <button onClick={() => toggleSettings(false)} className="tactile btn-surface icon-btn">
            <X size={16} />
          </button>
        </div>

        {/* Pill Sub-nav */}
        <div className="px-6 pb-3">
          <div
            className="inline-flex items-center gap-0.5 rounded-[14px] p-1"
            style={{ background: 'var(--surface)' }}
          >
            {(
              [
                { id: 'stt', label: '语音 API' },
                { id: 'llm', label: '大模型' },
                { id: 'pipeline', label: '偏好' },
              ] as const
            ).map((t) => (
              <button
                key={t.id}
                onClick={() => setTab(t.id)}
                className={`tactile h-8 rounded-[10px] px-4 text-[13px] ${
                  tab === t.id ? 'shadow-nav-pill font-semibold' : 'font-medium'
                }`}
                style={{
                  background: tab === t.id ? 'var(--bg-canvas)' : 'transparent',
                  color: tab === t.id ? 'var(--ink-primary)' : 'var(--ink-secondary)',
                }}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>

        {/* Body */}
        <div className="no-scrollbar flex-1 space-y-4 overflow-y-auto px-6 py-2">
          {tab === 'stt' && (
            <div className="space-y-4">
              <div className="space-y-3 rounded-[16px] p-4" style={{ background: 'var(--surface)' }}>
                <div className="flex items-center justify-between">
                  <span className="text-[13.5px] font-semibold">语音识别</span>
                  <button
                    disabled={testResults.stt?.busy}
                    onClick={handleTestSTT}
                    className="tactile inline-flex h-8 items-center gap-1 rounded-[10px] px-3 text-[12px] font-medium"
                    style={{ background: 'var(--bg-canvas)', color: 'var(--ink-primary)' }}
                  >
                    {testResults.stt?.busy ? (
                      <Loader2 size={12} className="animate-spin" />
                    ) : (
                      <PlugZap size={12} />
                    )}
                    <span>测通</span>
                  </button>
                </div>

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <SelectPicker
                    surface="canvas"
                    value={draft.stt.provider}
                    onChange={(pid) => {
                      const providerId = pid as AppSettings['stt']['provider'];
                      const preset = sttPresets.find((p) => p.id === providerId) as
                        | { name?: string; rt_model?: string; async_model?: string }
                        | undefined;
                      const providerChanged = draft.stt.provider !== providerId;
                      const keyIsMasked = draft.stt.api_key.includes('****');
                      setDraft({
                        ...draft,
                        stt: {
                          ...draft.stt,
                          provider: providerId,
                          rt_model: preset?.rt_model || draft.stt.rt_model,
                          async_model: preset?.async_model || draft.stt.async_model,
                          ...(providerChanged && keyIsMasked ? { api_key: '', has_api_key: false } : {}),
                        },
                      });
                      setTestResults((r) => {
                        const next = { ...r };
                        delete next.stt;
                        return next;
                      });
                      if (providerChanged && keyIsMasked) {
                        pushToast('warning', `已切换为 ${preset?.name || providerId}，请重新填入该厂商的语音 API Key`);
                      }
                    }}
                    options={sttPresets.map((p) => ({
                      value: String(p.id),
                      label: String(p.name),
                    }))}
                    className="w-full"
                    menuClassName="w-full"
                  />

                  <input
                    type="password"
                    value={draft.stt.api_key}
                    onChange={(e) =>
                      setDraft({ ...draft, stt: { ...draft.stt, api_key: e.target.value } })
                    }
                    placeholder="API Key"
                    className="input-flat h-10 px-3 text-[13px]"
                    style={{ background: 'var(--bg-canvas)' }}
                  />

                  <input
                    value={draft.stt.rt_model}
                    onChange={(e) =>
                      setDraft({ ...draft, stt: { ...draft.stt, rt_model: e.target.value } })
                    }
                    placeholder="实时模型"
                    className="input-flat font-mono-meta h-10 px-3 text-[12.5px]"
                    style={{ background: 'var(--bg-canvas)' }}
                  />

                  <input
                    value={draft.stt.async_model}
                    onChange={(e) =>
                      setDraft({ ...draft, stt: { ...draft.stt, async_model: e.target.value } })
                    }
                    placeholder="离线模型"
                    className="input-flat font-mono-meta h-10 px-3 text-[12.5px]"
                    style={{ background: 'var(--bg-canvas)' }}
                  />
                </div>

                {testResults.stt && !testResults.stt.busy && (
                  <div
                    className="flex items-center gap-1.5 rounded-[10px] px-3 py-2 text-[12px]"
                    style={{
                      background: testResults.stt.ok
                        ? 'var(--correct-fill)'
                        : 'var(--wrong-fill)',
                      color: testResults.stt.ok ? 'var(--correct-ink)' : 'var(--wrong-ink)',
                    }}
                  >
                    {testResults.stt.ok ? <CheckCircle2 size={14} /> : <XCircle size={14} />}
                    <span>{testResults.stt.message}</span>
                  </div>
                )}
              </div>

              <div className="space-y-2 rounded-[16px] p-4" style={{ background: 'var(--surface)' }}>
                <label className="block text-[13px] font-medium">代理地址</label>
                <input
                  value={draft.proxy_url}
                  onChange={(e) => setDraft({ ...draft, proxy_url: e.target.value })}
                  placeholder="留空时国内 API 自动直连，海外跟随系统代理；可填如 http://127.0.0.1:7897"
                  className="input-flat font-mono-meta h-10 px-3 text-[12.5px]"
                  style={{ background: 'var(--bg-canvas)' }}
                />
              </div>
            </div>
          )}

          {tab === 'llm' && (
            <div className="space-y-3">
              <div className="flex justify-end">
                <button
                  onClick={cloneRefineToAdvisorAndVision}
                  className="tactile btn-surface inline-flex h-8 items-center gap-1 rounded-[10px] px-3 text-[12px] font-medium"
                >
                  <Copy size={12} /> 复用槽位 1 Key 到槽位 2/3
                </button>
              </div>

              {SLOT_META.map(({ key, title, hint }) => {
                const slot = draft[key];
                const probe = testResults[key];
                const presetObj = llmPresets.find((p) => p.id === slot.provider) as
                  | { models?: string[] }
                  | undefined;

                return (
                  <div
                    key={key}
                    className="space-y-2.5 rounded-[16px] p-4"
                    style={{ background: 'var(--surface)' }}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
                        <h4 className="shrink-0 text-[13.5px] font-semibold">{title}</h4>
                        <span className="truncate text-[11.5px]" style={{ color: 'var(--ink-muted)' }}>
                          {hint}
                        </span>
                      </div>
                      <button
                        disabled={probe?.busy}
                        onClick={() => handleTestLLM(key)}
                        className="tactile inline-flex h-7.5 shrink-0 items-center gap-1 rounded-[9px] px-2.5 text-[12px] font-medium"
                        style={{ background: 'var(--bg-canvas)', color: 'var(--ink-primary)' }}
                      >
                        {probe?.busy ? (
                          <Loader2 size={12} className="animate-spin" />
                        ) : (
                          <PlugZap size={12} />
                        )}
                        <span>测通</span>
                      </button>
                    </div>

                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                      <SelectPicker
                        surface="canvas"
                        value={slot.provider}
                        onChange={(v) => applyPresetToSlot(key, String(v))}
                        options={llmPresets.map((p) => ({
                          value: String(p.id),
                          label: String(p.name),
                        }))}
                        className="w-full"
                        menuClassName="w-full"
                      />

                      <div className="flex gap-1.5">
                        <SelectPicker
                          surface="canvas"
                          value={slot.protocol}
                          onChange={(v) =>
                            updateSlot(key, {
                              protocol: v as LLMSlotConfig['protocol'],
                            })
                          }
                          options={[
                            { value: 'openai', label: 'OpenAI' },
                            { value: 'gemini', label: 'Gemini' },
                            { value: 'anthropic', label: 'Claude' },
                          ]}
                          className="w-24 shrink-0"
                          menuClassName="w-28"
                        />
                        <input
                          value={slot.model}
                          onChange={(e) => updateSlot(key, { model: e.target.value })}
                          list={`models-${key}`}
                          placeholder="模型 ID"
                          className="input-flat font-mono-meta h-9.5 flex-1 px-2.5 text-[12.5px]"
                          style={{ background: 'var(--bg-canvas)' }}
                        />
                        <datalist id={`models-${key}`}>
                          {(presetObj?.models || []).map((m) => (
                            <option key={m} value={m} />
                          ))}
                        </datalist>
                      </div>

                      <input
                        value={slot.base_url}
                        onChange={(e) => updateSlot(key, { base_url: e.target.value })}
                        placeholder="Base URL"
                        className="input-flat font-mono-meta h-9.5 px-2.5 text-[12px]"
                        style={{ background: 'var(--bg-canvas)' }}
                      />

                      <input
                        type="password"
                        value={slot.api_key}
                        onChange={(e) => updateSlot(key, { api_key: e.target.value })}
                        placeholder="API Key"
                        className="input-flat h-9.5 px-2.5 text-[12.5px]"
                        style={{ background: 'var(--bg-canvas)' }}
                      />
                    </div>

                    {probe && !probe.busy && (
                      <div
                        className="flex items-center gap-1.5 rounded-[10px] px-2.5 py-1.5 text-[12px]"
                        style={{
                          background: probe.ok ? 'var(--correct-fill)' : 'var(--wrong-fill)',
                          color: probe.ok ? 'var(--correct-ink)' : 'var(--wrong-ink)',
                        }}
                      >
                        {probe.ok ? <CheckCircle2 size={13} /> : <XCircle size={13} />}
                        <span>{probe.message}</span>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {tab === 'pipeline' && (
            <div className="grid grid-cols-1 gap-3 rounded-[16px] p-4 sm:grid-cols-2" style={{ background: 'var(--surface)' }}>
              <div>
                <label className="mb-1.5 block text-[12.5px] font-medium">句末停顿合并（秒）</label>
                <input
                  type="number"
                  step="0.1"
                  min="0.6"
                  max="5"
                  value={draft.pipeline.coalesce_sentence_pause_sec}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      pipeline: {
                        ...draft.pipeline,
                        coalesce_sentence_pause_sec: Number(e.target.value),
                      },
                    })
                  }
                  className="input-flat font-mono-meta h-10 px-3 text-[13px]"
                  style={{ background: 'var(--bg-canvas)' }}
                />
              </div>

              <div>
                <label className="mb-1.5 block text-[12.5px] font-medium">半截话等待（秒）</label>
                <input
                  type="number"
                  step="0.1"
                  min="1.0"
                  max="6"
                  value={draft.pipeline.coalesce_incomplete_pause_sec}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      pipeline: {
                        ...draft.pipeline,
                        coalesce_incomplete_pause_sec: Number(e.target.value),
                      },
                    })
                  }
                  className="input-flat font-mono-meta h-10 px-3 text-[13px]"
                  style={{ background: 'var(--bg-canvas)' }}
                />
              </div>

              <div>
                <label className="mb-1.5 block text-[12.5px] font-medium">脉络自动刷新间隔（秒）</label>
                <input
                  type="number"
                  min="60"
                  max="1200"
                  step="30"
                  value={draft.pipeline.digest_interval_sec}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      pipeline: {
                        ...draft.pipeline,
                        digest_interval_sec: Number(e.target.value),
                      },
                    })
                  }
                  className="input-flat font-mono-meta h-10 px-3 text-[13px]"
                  style={{ background: 'var(--bg-canvas)' }}
                />
              </div>

              <div>
                <label className="mb-1.5 block text-[12.5px] font-medium">双语顺序</label>
                <SelectPicker
                  surface="canvas"
                  value={draft.pipeline.timeline_order}
                  onChange={(v) =>
                    setDraft({
                      ...draft,
                      pipeline: {
                        ...draft.pipeline,
                        timeline_order: v as 'original_first' | 'translation_first',
                      },
                    })
                  }
                  options={[
                    { value: 'original_first', label: '原文在上' },
                    { value: 'translation_first', label: '译文在上' },
                  ]}
                  className="w-full"
                  menuClassName="w-full"
                />
              </div>

              <label
                className="flex cursor-pointer items-center justify-between gap-3 rounded-[12px] px-3.5 py-2.5 sm:col-span-2"
                style={{ background: 'var(--bg-canvas)' }}
              >
                <div className="min-w-0">
                  <div className="text-[12.5px] font-medium">左栏翻译深度思考</div>
                  <div className="text-[11px]" style={{ color: 'var(--ink-muted)' }}>
                    默认关闭（约 1 秒极速顺句与意译）；开启后耗时约 3–5 秒，适合极重口音场景
                  </div>
                </div>
                <input
                  type="checkbox"
                  checked={Boolean(draft.pipeline.refine_thinking)}
                  onChange={(e) =>
                    setDraft({
                      ...draft,
                      pipeline: {
                        ...draft.pipeline,
                        refine_thinking: e.target.checked,
                      },
                    })
                  }
                  className="h-4 w-4 shrink-0 accent-[var(--selected-badge)]"
                />
              </label>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-2 px-6 py-4">
          <button
            onClick={() => toggleSettings(false)}
            className="tactile btn-surface h-10 rounded-[12px] px-4 text-[13px] font-medium"
          >
            取消
          </button>
          <button
            disabled={saving}
            onClick={handleSave}
            className="tactile btn-cta inline-flex h-10 items-center gap-1.5 rounded-[12px] px-5 text-[13px] font-medium"
          >
            {saving && <Loader2 size={13} className="animate-spin" />}
            <span>保存</span>
          </button>
        </div>
      </div>
    </div>
  );
};
