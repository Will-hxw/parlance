import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ImagePlus, Loader2, PanelRightClose, RotateCcw, Square, X } from 'lucide-react';
import { useShallow } from 'zustand/react/shallow';
import { api } from '../api/client';
import { useMeetingStore } from '../stores/meetingStore';
import { MarkdownBlock } from './MarkdownBlock';

const MAX_PASTE_IMAGE_BYTES = 10 * 1024 * 1024;

const QUICK_CAPSULES = [
  { label: '拟英文', prompt: '帮我把这段意思翻成自然口语的会议英文：' },
  { label: '近5分钟', prompt: '用 3 条简洁要点总结刚这 5 分钟讨论了什么、有什么结论。' },
  { label: '找漏洞', prompt: '平实指出刚才这段话有哪些隐含前提、没说清的边界条件，或和背景资料不一致的地方。' },
  { label: '核资料', prompt: '对照我们上传的资料，核一下刚才提到的数据和结论是否一致，有出入标出页码。' },
];

function uploadPathToUrl(filePath?: string): string {
  if (!filePath) return '';
  const normalized = filePath.replace(/\\/g, '/');
  const marker = '/uploads/';
  const idx = normalized.lastIndexOf(marker);
  if (idx >= 0) {
    return `/api/uploads/${normalized.slice(idx + marker.length)}`;
  }
  return '';
}

export const ChatColumn: React.FC = () => {
  const {
    meeting,
    settings,
    utterances,
    speakers,
    chatMessages,
    quotedUtteranceId,
    setQuotedUtteranceId,
    appendChatMessage,
    toggleChatColumn,
    jumpToTimeMs,
    pushToast,
  } = useMeetingStore(
    useShallow((s) => ({
      meeting: s.meeting,
      settings: s.settings,
      utterances: s.utterances,
      speakers: s.speakers,
      chatMessages: s.chatMessages,
      quotedUtteranceId: s.quotedUtteranceId,
      setQuotedUtteranceId: s.setQuotedUtteranceId,
      appendChatMessage: s.appendChatMessage,
      toggleChatColumn: s.toggleChatColumn,
      jumpToTimeMs: s.jumpToTimeMs,
      pushToast: s.pushToast,
    }))
  );

  const [chatInput, setChatInput] = useState('');
  const [chatSending, setChatSending] = useState(false);
  const [streamingReply, setStreamingReply] = useState('');
  const [streamingThinking, setStreamingThinking] = useState('');
  const [streamingStatus, setStreamingStatus] = useState('');
  const [failedRetry, setFailedRetry] = useState<{
    message: string;
    prompt: string;
    imagePath: string;
    quotedId: string;
  } | null>(null);
  const [pastedImage, setPastedImage] = useState<{
    image_path: string;
    thumb_url: string;
  } | null>(null);
  const [uploadingImage, setUploadingImage] = useState(false);

  const listRef = useRef<HTMLDivElement>(null);
  const isAtBottomRef = useRef(true);
  const chatAbortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const imgFileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    return () => {
      chatAbortRef.current?.abort();
      chatAbortRef.current = null;
    };
  }, []);

  const speakerMap = useMemo(() => {
    const m: Record<string, string> = {};
    for (const s of speakers) m[s.id] = s.display_name;
    return m;
  }, [speakers]);

  const utteranceMap = useMemo(() => {
    const m: Record<string, (typeof utterances)[number]> = {};
    for (const u of utterances) m[u.id] = u;
    return m;
  }, [utterances]);

  const quotedUtt = useMemo(
    () => (quotedUtteranceId ? utteranceMap[quotedUtteranceId] || null : null),
    [quotedUtteranceId, utteranceMap]
  );

  useEffect(() => {
    const el = listRef.current;
    if (!el || !isAtBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [chatMessages.length, streamingReply, streamingThinking, chatSending]);

  useEffect(() => {
    if (quotedUtteranceId) {
      inputRef.current?.focus();
    }
  }, [quotedUtteranceId]);

  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 112)}px`;
  }, [chatInput]);

  if (!meeting) return null;

  const activeModel =
    (settings?.llm_vision?.has_api_key || settings?.llm_vision?.api_key
      ? settings?.llm_vision?.model
      : settings?.llm_advisor?.model) || 'deepseek-flash';

  const uploadImageFile = async (file: File) => {
    if (file.size > MAX_PASTE_IMAGE_BYTES) {
      pushToast('warning', '单张截图不能超过 10MB');
      return;
    }
    const targetMeetingId = meeting.id;
    setUploadingImage(true);
    try {
      const dataUri = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ''));
        reader.onerror = () => reject(new Error('读取图片失败'));
        reader.readAsDataURL(file);
      });
      const res = await api.pasteImage(targetMeetingId, {
        data_uri: dataUri,
        filename: file.name || `ppt_${Date.now()}.png`,
        add_to_context: false,
      });
      if (useMeetingStore.getState().activeMeetingId === targetMeetingId) {
        setPastedImage({
          image_path: res.image_path,
          thumb_url: res.thumb_url,
        });
      }
    } catch (err) {
      pushToast('error', (err as Error).message);
    } finally {
      setUploadingImage(false);
    }
  };

  const handlePaste = async (e: React.ClipboardEvent) => {
    if (uploadingImage || chatSending) return;
    const items = e.clipboardData?.items;
    if (!items) return;
    for (const item of Array.from(items)) {
      if (item.type.startsWith('image/')) {
        e.preventDefault();
        const file = item.getAsFile();
        if (file) {
          await uploadImageFile(file);
        }
        return;
      }
    }
  };

  const handleSendChat = async (
    overrideText?: string,
    overrideOpts?: { imagePath?: string; quotedId?: string }
  ) => {
    const text = (overrideText ?? chatInput).trim();
    const imgPath = overrideOpts?.imagePath ?? (pastedImage?.image_path || '');
    const qId = overrideOpts?.quotedId ?? (quotedUtteranceId || '');
    if ((!text && !imgPath) || chatSending || uploadingImage) return;

    const targetMeetingId = meeting.id;
    chatAbortRef.current?.abort();
    const ctrl = new AbortController();
    chatAbortRef.current = ctrl;

    setChatSending(true);
    setStreamingReply('');
    setStreamingThinking('');
    setStreamingStatus('');
    setFailedRetry(null);
    isAtBottomRef.current = true;

    const prevInput = chatInput;
    const prevImg = pastedImage;
    const prevQuoted = quotedUtteranceId;
    let userMsgAccepted = false;
    let streamErrored = '';

    if (overrideText === undefined) {
      setChatInput('');
      setPastedImage(null);
      setQuotedUtteranceId(null);
    }

    try {
      let acc = '';
      let thinkAcc = '';
      await api.streamChat(
        targetMeetingId,
        { content: text, image_path: imgPath, quoted_utterance_id: qId },
        (evt) => {
          if (ctrl.signal.aborted) return;
          if (useMeetingStore.getState().activeMeetingId !== targetMeetingId) return;
          if (evt.type === 'user_message' && evt.message) {
            userMsgAccepted = true;
            appendChatMessage(evt.message as never);
          } else if (evt.type === 'status' || evt.type === 'tool_call') {
            setStreamingStatus(String(evt.text || evt.name || '正在调阅会议记录…'));
          } else if (evt.type === 'thinking') {
            thinkAcc += String(evt.text || '');
            setStreamingThinking(thinkAcc);
          } else if (evt.type === 'delta') {
            acc += String(evt.text || '');
            setStreamingReply(acc);
          } else if (evt.type === 'done' && evt.message) {
            setStreamingReply('');
            setStreamingThinking('');
            setStreamingStatus('');
            appendChatMessage(evt.message as never);
          } else if (evt.type === 'error') {
            streamErrored = String(evt.message || '回复失败');
            pushToast('error', streamErrored);
          }
        },
        ctrl.signal
      );
      if (streamErrored) {
        setFailedRetry({ message: streamErrored, prompt: text, imagePath: imgPath, quotedId: qId });
      }
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        const msg = (err as Error).message;
        if (!userMsgAccepted && overrideText === undefined) {
          setChatInput(prevInput);
          setPastedImage(prevImg);
          setQuotedUtteranceId(prevQuoted);
        } else {
          setFailedRetry({ message: msg, prompt: text, imagePath: imgPath, quotedId: qId });
        }
        pushToast('error', msg);
      }
    } finally {
      if (chatAbortRef.current === ctrl) {
        chatAbortRef.current = null;
      }
      setChatSending(false);
      setStreamingReply('');
      setStreamingThinking('');
      setStreamingStatus('');
    }
  };

  return (
    <section
      className="flex h-full flex-col overflow-hidden"
      style={{ background: 'var(--bg-canvas)' }}
      onPaste={handlePaste}
    >
      {/* Header aligned to 56px with left & middle columns */}
      <div className="flex h-14 shrink-0 items-center justify-between gap-2 px-4">
        <div className="flex min-w-0 items-center gap-2">
          <h2 className="shrink-0 text-[13.5px] font-semibold" style={{ color: 'var(--ink-primary)' }}>
            对话
          </h2>
          <span
            className="font-mono-meta max-w-[136px] truncate rounded-[8px] px-2 py-0.5 text-[11px]"
            style={{ background: 'var(--surface)', color: 'var(--ink-muted)' }}
            title={activeModel}
          >
            {activeModel}
          </span>
        </div>

        <button
          onClick={() => toggleChatColumn(false)}
          title="收起对话列"
          className="tactile flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px] bg-transparent hover:bg-[var(--surface)]"
          style={{ color: 'var(--ink-muted)' }}
        >
          <PanelRightClose size={15} />
        </button>
      </div>

      {/* Full-height scrollable message list */}
      <div
        ref={listRef}
        onScroll={() => {
          const el = listRef.current;
          if (!el) return;
          isAtBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 64;
        }}
        className="flex-1 space-y-3 overflow-y-auto px-4 pb-3"
      >
        {chatMessages.length === 0 && !chatSending ? (
          <div
            className="rounded-[16px] p-7 text-center"
            style={{ background: 'var(--surface)' }}
          >
            <p className="text-[14px] font-medium" style={{ color: 'var(--ink-primary)' }}>
              随时提问
            </p>
            <p className="mt-1.5 text-[12.5px] leading-relaxed" style={{ color: 'var(--ink-muted)' }}>
              共享全场脉络与背景文档
              <br />
              支持引用发言与 Ctrl+V 贴图追问
            </p>
          </div>
        ) : (
          <>
            {chatMessages.map((msg) => {
              const isUser = msg.role === 'user';
              const imgUrl = uploadPathToUrl(msg.image_path);
              const qUtt = msg.quoted_utterance_id ? utteranceMap[msg.quoted_utterance_id] : null;
              return (
                <div
                  key={msg.id}
                  className={`flex flex-col ${isUser ? 'items-end' : 'items-start'}`}
                >
                  <div
                    className={`max-w-[92%] rounded-[16px] px-3.5 py-2.5 text-[13.5px] ${
                      isUser ? 'rounded-br-[6px]' : 'rounded-bl-[6px]'
                    }`}
                    style={{
                      background: isUser ? 'var(--cta-bg)' : 'var(--surface)',
                      color: isUser ? 'var(--cta-ink)' : 'var(--ink-primary)',
                    }}
                  >
                    {isUser && qUtt && (
                      <div
                        className="mb-1.5 truncate rounded-[8px] px-2 py-1 text-[11px] opacity-85"
                        style={{
                          background: 'color-mix(in srgb, var(--cta-ink) 12%, transparent)',
                        }}
                      >
                        引用 {speakerMap[qUtt.speaker_id] || 'Speaker'}：{qUtt.corrected_text}
                      </div>
                    )}

                    {isUser && imgUrl && (
                      <a href={imgUrl} target="_blank" rel="noreferrer" className="mb-2 block">
                        <img
                          src={imgUrl}
                          alt="截屏"
                          className="max-h-40 w-auto rounded-[10px] object-contain"
                        />
                      </a>
                    )}

                    {isUser ? (
                      <p className="m-0 whitespace-pre-wrap break-words leading-relaxed">
                        {msg.content}
                      </p>
                    ) : (
                      <MarkdownBlock
                        content={msg.content}
                        className="break-words text-[13.5px]"
                        onJumpTimeMs={jumpToTimeMs}
                      />
                    )}
                  </div>
                </div>
              );
            })}

            {chatSending && (
              <div className="flex flex-col items-start">
                <div
                  className="max-w-[92%] space-y-2 rounded-[16px] rounded-bl-[6px] px-3.5 py-2.5"
                  style={{ background: 'var(--selected-fill)' }}
                >
                  {(!streamingReply || streamingStatus) && (
                    <div className="space-y-1">
                      <div
                        className="flex items-center gap-2 text-[12px] font-medium"
                        style={{ color: 'var(--selected-ink)' }}
                      >
                        <Loader2 size={12} className="animate-spin shrink-0" />
                        <span>{streamingStatus || '深度思考中…'}</span>
                      </div>
                      {!streamingReply && streamingThinking && (
                        <p
                          className="m-0 text-[11.5px] leading-relaxed opacity-75"
                          style={{ color: 'var(--selected-ink)' }}
                        >
                          {streamingThinking.replace(/\s+/g, ' ').trim().length > 72
                            ? '…' + streamingThinking.replace(/\s+/g, ' ').trim().slice(-72)
                            : streamingThinking.replace(/\s+/g, ' ').trim()}
                        </p>
                      )}
                    </div>
                  )}
                  {streamingReply && (
                    <MarkdownBlock
                      content={streamingReply}
                      className="break-words text-[13.5px]"
                      onJumpTimeMs={jumpToTimeMs}
                    />
                  )}
                </div>
              </div>
            )}

            {!chatSending && failedRetry && (
              <div className="flex flex-col items-start">
                <div
                  className="flex max-w-[92%] items-center gap-2.5 rounded-[14px] px-3.5 py-2 text-[12.5px]"
                  style={{ background: 'var(--wrong-fill)', color: 'var(--wrong-ink)' }}
                >
                  <span className="min-w-0 break-words">{failedRetry.message}</span>
                  <button
                    onClick={() =>
                      handleSendChat(failedRetry.prompt, {
                        imagePath: failedRetry.imagePath,
                        quotedId: failedRetry.quotedId,
                      })
                    }
                    className="tactile inline-flex shrink-0 items-center gap-1 rounded-[8px] px-2 py-1 text-[11.5px] font-medium"
                    style={{ background: 'var(--bg-canvas)', color: 'var(--ink-primary)' }}
                  >
                    <RotateCcw size={11} /> 重试
                  </button>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* Bottom Composer */}
      <div className="shrink-0 px-3.5 pb-3 pt-1">
        {/* Compact quick pills — fill composer for editing instead of auto-sending */}
        <div className="no-scrollbar mb-2 flex flex-wrap items-center gap-1.5">
          {QUICK_CAPSULES.map((c) => (
            <button
              key={c.label}
              disabled={chatSending}
              onClick={() => {
                const cur = chatInput.trim();
                const isExistingPreset = QUICK_CAPSULES.some((p) => cur === p.prompt.trim());
                const nextText =
                  cur && !isExistingPreset && !cur.startsWith(c.prompt)
                    ? `${c.prompt}\n${cur}`
                    : c.prompt;
                setChatInput(nextText);
                requestAnimationFrame(() => {
                  const el = inputRef.current;
                  if (el) {
                    el.focus();
                    el.setSelectionRange(nextText.length, nextText.length);
                  }
                });
              }}
              className="tactile btn-surface rounded-[8px] px-2 py-1 text-[11.5px] font-medium whitespace-nowrap"
              style={{ color: 'var(--ink-secondary)' }}
            >
              {c.label}
            </button>
          ))}
        </div>

        {/* Quoted utterance & pasted screenshot previews */}
        {(quotedUtt || pastedImage) && (
          <div className="mb-2 flex flex-wrap items-center gap-1.5">
            {quotedUtt && (
              <div
                className="inline-flex max-w-full items-center gap-1.5 rounded-[10px] px-2.5 py-1 text-[11.5px]"
                style={{ background: 'var(--selected-fill)', color: 'var(--selected-ink)' }}
              >
                <span className="max-w-[200px] truncate">
                  {speakerMap[quotedUtt.speaker_id] || 'Speaker'}：{quotedUtt.corrected_text}
                </span>
                <button
                  onClick={() => setQuotedUtteranceId(null)}
                  className="shrink-0 bg-transparent"
                  style={{ color: 'var(--selected-ink)' }}
                >
                  <X size={12} />
                </button>
              </div>
            )}

            {pastedImage && (
              <div
                className="inline-flex items-center gap-2 rounded-[10px] px-2 py-1 text-[11.5px]"
                style={{ background: 'var(--surface)' }}
              >
                <img
                  src={pastedImage.thumb_url}
                  alt=""
                  className="h-7 w-10 rounded-[6px] object-cover"
                />
                <span style={{ color: 'var(--ink-secondary)' }}>已附图</span>
                <button
                  onClick={() => setPastedImage(null)}
                  className="shrink-0 bg-transparent"
                  style={{ color: 'var(--ink-muted)' }}
                >
                  <X size={12} />
                </button>
              </div>
            )}
          </div>
        )}

        {/* Borderless tactile composer */}
        <div className="chat-composer-form flex items-end gap-1.5 p-2">
          <input
            ref={imgFileRef}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = '';
              if (f) uploadImageFile(f);
            }}
          />
          <button
            type="button"
            disabled={uploadingImage || chatSending}
            onClick={() => imgFileRef.current?.click()}
            title="附截图（也可直接 Ctrl+V）"
            className="tactile flex h-8.5 w-8.5 shrink-0 items-center justify-center rounded-[10px] bg-transparent hover:bg-[var(--bg-canvas)]"
            style={{ color: 'var(--ink-muted)' }}
          >
            {uploadingImage ? <Loader2 size={14} className="animate-spin" /> : <ImagePlus size={15} />}
          </button>

          <textarea
            ref={inputRef}
            rows={1}
            value={chatInput}
            onChange={(e) => setChatInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                handleSendChat();
              }
            }}
            placeholder="提问，或 Ctrl+V 贴图..."
            className="max-h-28 min-h-[34px] flex-1 resize-none bg-transparent px-1 py-1.5 text-[13.5px] leading-snug outline-none"
            style={{ color: 'var(--ink-primary)' }}
          />
          {chatSending ? (
            <button
              type="button"
              onClick={() => chatAbortRef.current?.abort()}
              title="停止生成"
              className="tactile inline-flex h-8.5 shrink-0 items-center gap-1 rounded-[10px] px-3 text-[12.5px] font-medium"
              style={{ background: 'var(--wrong-fill)', color: 'var(--wrong-ink)' }}
            >
              <Square size={11} className="fill-current" /> 停止
            </button>
          ) : (
            <button
              disabled={uploadingImage || (!chatInput.trim() && !pastedImage)}
              onClick={() => handleSendChat()}
              className="tactile btn-cta h-8.5 shrink-0 rounded-[10px] px-3.5 text-[12.5px] font-medium"
            >
              发送
            </button>
          )}
        </div>
      </div>
    </section>
  );
};
