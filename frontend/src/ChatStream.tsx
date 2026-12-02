import React, { useState, useRef, useEffect } from "react";
import './ChatStream.css';
import { renderAgentJson } from "./RenderAgentJson";
import { speak } from "./VoiceOver";
import { ForecastTable } from "./ForecastTable";
import { useChatHistory, type ChatMessage as IMessage } from "./useChatHistory";
import "./ChatHistory.css";

const Icon = ({ name, size = 20 }: { name: string; size?: number }) => {
  const paths: Record<string, React.ReactNode> = {
    plus: <path d="M12 5v14M5 12h14" />,
    arrow: <path d="m5 12 7-7 7 7M12 5v14" />,
    mic: <><rect x="9" y="3" width="6" height="12" rx="3" /><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3m-4 0h8" /></>,
    stop: <rect x="6" y="6" width="12" height="12" rx="3" fill="currentColor" stroke="none" />,
    chat: <path d="M20 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-1 1v-8.5A8.5 8.5 0 1 1 20 11.5Z" />,
    search: <><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 4 4" /></>,
    repeat: <path d="m16 3 4 4-4 4M20 7H8a5 5 0 0 0-5 5m5 9-4-4 4-4m-4 4h12a5 5 0 0 0 5-5" />,
    chart: <path d="M4 4v16h16M8 15l4-5 4 2 4-6" />,
    shield: <><path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z" /><path d="m8 12 3 3 5-6" /></>,
    chevron: <path d="m9 6 6 6-6 6" />,
    sparkle: <path d="m12 3 2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3Z" />,
  };
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name] || paths.sparkle}</svg>;
};

const ChatStream: React.FC = () => {
  const { chats, sessionId, dialog, setDialog, activePreview, setActivePreview,
    retryPreview, setRetryPreview, open, storageError } = useChatHistory();
  const [showHistory, setShowHistory] = useState(false);
  const [input, setInput] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const [isMakingDecision, setIsMakingDecision] = useState(false);
  const eventSourceRef = useRef<EventSource | null>(null);
  const chatRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    const field = inputRef.current;
    if (!field) return;
    field.style.height = "auto";
    field.style.height = Math.min(field.scrollHeight, 144) + "px";
  }, [input]);

  const [voiceState, setVoiceState] = useState<"idle" | "waiting" | "recording">("idle");
  const [voiceStatus, setVoiceStatus] = useState("");
  const recorderRef = useRef<MediaRecorder | null>(null);
  const voiceRequestRef = useRef<AbortController | null>(null);
  const recordingTimer = useRef<number | null>(null);

  const handleMicClick = async () => {
    const currentRecorder = recorderRef.current;
    if (currentRecorder?.state === "recording") {
      setVoiceState("waiting");
      currentRecorder.stop();
      return;
    }
    if (voiceRequestRef.current) return;
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      setVoiceStatus("Этот браузер не поддерживает запись с микрофона. Откройте локальный чат в Chrome.");
      return;
    }

    const request = new AbortController();
    voiceRequestRef.current = request;
    setVoiceState("waiting");
    setVoiceStatus("Ожидаю доступ к микрофону…");
    let stream: MediaStream | undefined;
    const reset = () => {
      stream?.getTracks().forEach(track => track.stop());
      if (voiceRequestRef.current === request) {
        if (recordingTimer.current !== null) {
          window.clearTimeout(recordingTimer.current);
          recordingTimer.current = null;
        }
        recorderRef.current = null;
        voiceRequestRef.current = null;
        setVoiceState("idle");
      }
    };

    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (request.signal.aborted) {
        reset();
        return;
      }
      const recorder = new MediaRecorder(stream);
      recorderRef.current = recorder;
      const chunks: Blob[] = [];
      recorder.ondataavailable = event => {
        if (event.data.size) chunks.push(event.data);
      };
      recorder.onerror = () => {
        if (request.signal.aborted) return;
        setVoiceStatus("Запись прервалась. Попробуйте ещё раз.");
        request.abort();
        reset();
      };
      recorder.onstop = async () => {
        stream?.getTracks().forEach(track => track.stop());
        if (request.signal.aborted) return;
        setVoiceState("waiting");
        setVoiceStatus("Распознаю запись…");
        const audio = new Blob(chunks, { type: recorder.mimeType || chunks[0]?.type || "audio/webm" });
        let timedOut = false;
        const recognitionTimeout = window.setTimeout(() => {
          timedOut = true;
          request.abort();
        }, 30000);
        try {
          const response = await fetch("/api/voice/transcribe", {
            method: "POST",
            headers: { "Content-Type": audio.type },
            body: audio,
            signal: request.signal,
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.detail || "Распознавание недоступно. Попробуйте ещё раз.");
          setInput(result.text);
          setVoiceStatus(result.needsReview
            ? "Часть записи распознана неуверенно. Сверьте получателя и сумму перед отправкой."
            : "Текст готов. Проверьте его и нажмите «Отправить».");
        } catch (error) {
          if (timedOut && voiceRequestRef.current === request) {
            setVoiceStatus("Распознавание заняло слишком много времени. Запишите короткую команду или введите её вручную.");
          } else if (!request.signal.aborted) {
            setVoiceStatus(error instanceof Error && !(error instanceof TypeError)
              ? error.message : "Не удалось связаться с локальным распознаванием.");
          }
        } finally {
          window.clearTimeout(recognitionTimeout);
          reset();
        }
      };
      recorder.start();
      setVoiceState("recording");
      setVoiceStatus("Идёт запись. Нажмите кнопку ещё раз, чтобы остановить.");
      recordingTimer.current = window.setTimeout(() => {
        if (recorder.state === "recording") recorder.stop();
      }, 20000);
    } catch (error) {
      reset();
      if (!request.signal.aborted) {
        setVoiceStatus(error instanceof DOMException && error.name === "NotAllowedError"
          ? "Разрешите доступ к микрофону в настройках браузера."
          : "Не удалось начать запись. Проверьте микрофон.");
      }
    }
  };

  // авто-прокрутка
  useEffect(() => {
    chatRef.current?.scrollTo({
      top: chatRef.current.scrollHeight,
      behavior: "smooth"
    });
  }, [dialog]);

  // очистка при размонтировании
  useEffect(() => {
    return () => {
      eventSourceRef.current?.close();
      const voiceRequest = voiceRequestRef.current;
      voiceRequestRef.current = null;
      voiceRequest?.abort();
      if (recordingTimer.current !== null) window.clearTimeout(recordingTimer.current);
      recordingTimer.current = null;
      const recorder = recorderRef.current;
      if (recorder?.state === "recording") recorder.stop();
      recorder?.stream.getTracks().forEach(track => track.stop());
    };
  }, []);

  const parseChunk = (text: string) => {
    try {
      return JSON.parse(text);
    } catch {
      return null;
    }
  };

  const decidePayment = async (previewId: string, accept: boolean) => {
    if (isStreaming || isMakingDecision || activePreview !== previewId) return;
    setIsMakingDecision(true);
    setDialog(prev => [...prev, { type: "user", text: accept ? "Да, отправить в симуляцию" : "Нет" }]);
    try {
      const response = await fetch(`/api/chat/payment/${previewId}/decision`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sessionId, accept }),
      });
      const result = await response.json();
      setDialog(prev => [...prev, { type: "agent", text: result.text }]);
      if (result.outcome === "retry") {
        setRetryPreview(previewId);
      } else if (response.ok || response.status === 409 || result.outcome === "blocked" || result.outcome === "unknown") {
        setActivePreview(current => current === previewId ? null : current);
        setRetryPreview(null);
      }
    } catch {
      setDialog(prev => [...prev, {
        type: "agent",
        text: "Ответ сервера не получен. Повторите действие из того же превью.",
      }]);
    } finally {
      setIsMakingDecision(false);
    }
  };

  const startStream = () => {
    if (!input.trim() || isStreaming || isMakingDecision || voiceState !== "idle") return;
    const prompt = input;

    // Добавляем сообщение пользователя
    setDialog(prev => [...prev, { type: "user", text: prompt }]);

    // Создаём пустой ответ агента
    setDialog(prev => [...prev, { type: "agent", text: "", json: null }]);
    setIsStreaming(true);

    const query = new URLSearchParams({ prompt, sessionId });
    if (new URLSearchParams(window.location.search).get("demoFailure") === "true") {
      query.set("demoFailure", "true");
    }
    const url = `/api/chat/stream?${query}`;
    const es = new EventSource(url);
    eventSourceRef.current = es;
    let hasReply = false;
    const finish = () => {
      es.close();
      eventSourceRef.current = null;
      setIsStreaming(false);
    };

    es.onmessage = (event) => {
      if (eventSourceRef.current !== es) return;
      if (event.data === "[DONE]") {
        finish();
        return;
      }

      const parsed = parseChunk(event.data);
      hasReply ||= Boolean(parsed?.text || parsed?.intent || parsed?.status);

      if (parsed?.clearPaymentPreview) {
        setActivePreview(null);
        setRetryPreview(null);
      }
      if (parsed && typeof parsed.paymentPreview === "string") {
        setActivePreview(parsed.paymentPreview);
        setRetryPreview(null);
        setDialog(prev => [...prev.slice(0, -1), {
          type: "agent", text: parsed.text, paymentPreview: parsed.paymentPreview,
        }]);
        return;
      }
      if (parsed?.forecast || parsed?.choices) {
        setDialog(prev => [...prev.slice(0, -1), {
          type: "agent", text: parsed.text, forecast: parsed.forecast, choices: parsed.choices,
        }]);
        return;
      }

      // Обработка сигнала завершения
      if (parsed && parsed.end) {
        finish();
        return;
      }

      // Обработка ошибок валидации
      if (parsed && parsed.validation_error) {
        console.warn("Validation error:", parsed.validation_error);
        return;
      }

      // Обработка JSON (с json_complete или без)
      if (parsed && (parsed.intent || parsed.status)) {
        if (parsed.status === "clarification_required") {
          speak(parsed.question); // voice-over

          setDialog(prev => {
            const newDialog = [...prev];
            newDialog[newDialog.length - 1] = {
              type: "agent",
              text: "",
              json: parsed
            };
            return newDialog;
          });
          
          // Если это json_complete, останавливаем стриминг, но не закрываем соединение
          if (parsed.json_complete) {
            setIsStreaming(false);
          }
          return;
        }

        // Финальный JSON - обновляем блок
        setDialog(prev => {
          const newDialog = [...prev];
          newDialog[newDialog.length - 1] = {
            type: "agent",
            text: "",
            json: parsed
          };
          return newDialog;
        });
        
        // Если это json_complete, останавливаем стриминг
        if (parsed.json_complete) {
          setIsStreaming(false);
        }
        return;
      }

      if (parsed && parsed.text) {
        // обычный текст стриминга
        setDialog(prev => {
          const last = prev[prev.length - 1];
          const newDialog = [...prev];
          newDialog[newDialog.length - 1] = {
            ...last,
            text: parsed.replaceText ? parsed.text : last.text + parsed.text
          };
          return newDialog;
        });
      }
    };

    es.onerror = () => {
      if (eventSourceRef.current !== es) return;
      finish();
      if (hasReply) return;
      setDialog(prev => [...prev.slice(0, -1), {
        type: "agent", text: "Не удалось получить ответ. Повторите запрос или откройте новый диалог.",
      }]);
      setInput(current => current || prompt);
    };

    setInput('');
  };

  const stopStream = () => {
    eventSourceRef.current?.close();
    eventSourceRef.current = null;
    setIsStreaming(false);
  };

  const renderMessage = (msg: IMessage, i: number) => {
    if (msg.type === "user") {
      return <div className="user" key={i}>
        <div className="user-card">{msg.text}</div>
      </div>;
    }

    // агент
    if (msg.type === "agent" && msg.json) {
      return (
        <div className="agent" key={i}>
          {renderAgentJson(msg.json, i, setInput)}
        </div>
      );
    }

    const previewId = msg.paymentPreview;
    return <div className="agent" key={i}>
      <div className="agent-avatar text"><Icon name="sparkle" size={17} /></div>
      <div className="agent-text-card">
        {msg.forecast ? msg.text.replace(/Движение средств:\n[\s\S]*?(?=Минимальный прогнозный остаток:)/, "") : msg.text || (isStreaming && i === dialog.length - 1 ? (
          <span className="typing-indicator" role="status" aria-label="СберГид готовит ответ"><i /><i /><i /></span>
        ) : null)}
        {msg.forecast && <ForecastTable forecast={msg.forecast} />}
        {msg.choices && i === dialog.length - 1 && (
          <div className="clarification-options">
            {msg.choices.map(choice => (
              <button key={choice} type="button" className="clarification-button"
                disabled={isStreaming || isMakingDecision} onClick={() => setInput(choice)}>{choice}</button>
            ))}
          </div>
        )}
        {previewId && previewId === activePreview && (
          <div className="clarification-options">
            <button type="button" className="clarification-button" disabled={isStreaming || isMakingDecision}
              onClick={() => void decidePayment(previewId, true)}>
              {retryPreview === activePreview ? "Повторить отправку" : "Да, отправить в симуляцию"}
            </button>
            {retryPreview !== activePreview && (
              <button type="button" className="clarification-button" disabled={isStreaming || isMakingDecision}
                onClick={() => void decidePayment(previewId, false)}>Нет</button>
            )}
          </div>
        )}
      </div>      
    </div>;
  };

  const busy = isStreaming || isMakingDecision || voiceState !== 'idle';
  const switchChat = (chat?: (typeof chats)[number]) => {
    if (busy) return;
    eventSourceRef.current?.close();
    open(chat);
    setInput(''); setVoiceStatus(''); setShowHistory(false);
  };
  const newChat = () => switchChat();
  const historyList = <nav className="dialog-history" aria-label="История диалогов">
    <h2>История диалогов</h2>
    {storageError && <p role="status">Браузер не смог сохранить историю.</p>}
    {chats.length === 0 && <p>Пока нет диалогов</p>}
    {chats.map(chat => {
      const title = chat.messages.find(m => m.type === 'user')?.text.trim() || 'Диалог';
      return <button type="button" key={chat.id} title={title} aria-current={chat.id === sessionId ? 'page' : undefined}
        disabled={busy} onClick={() => switchChat(chat)}><Icon name="chat" size={16} /><span>{title}</span></button>;
    })}
  </nav>;
  const suggestions = [
    { icon: "search", title: "Найти платёж", detail: "Нужная операция за пару слов", prompt: "Когда я в последний раз рассчитывался с ООО Альфа?" },
    { icon: "repeat", title: "Повторить оплату", detail: "По реквизитам прошлого платежа", prompt: "Найди последний платёж ООО Альфа и повтори его" },
    { icon: "chart", title: "Оценить расходы", detail: "Понять, хватит ли средств", prompt: "Хватит ли на повтор последнего платежа ООО Альфа до конца месяца?" },
  ];
  return (
    <div className="sbergid-app">
      <aside className="sidebar">
        <a className="brand" href="/" aria-label="СберГид — главная"><span className="brand-mark"><Icon name="sparkle" size={25} /></span><span>СберГид<span className="brand-subtitle">Бизнес начинается с вас</span></span></a>
        <button className="new-chat" onClick={newChat} disabled={busy}><Icon name="plus" />Новый диалог</button>
        {historyList}
        <div className="sidebar-bottom"><span className="profile-avatar">ИП</span><div><strong>Бизнес-пространство</strong><span>Демонстрационная среда</span></div></div>
      </aside>
      <main className="dashboard-page-wrapper">
        <header className="chat-header"><button type="button" className="mobile-history-toggle" aria-label="Меню диалогов" aria-controls="mobile-dialog-menu" aria-expanded={showHistory} onClick={() => setShowHistory(value => !value)}><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M3 6h18 M3 12h18 M3 18h18" /></svg></button><div className="header-actions"><span className="demo-badge"><span />Демо</span></div></header>
        <div id="mobile-dialog-menu" hidden={!showHistory} className="mobile-history"><button className="new-chat" onClick={newChat} disabled={busy}><Icon name="plus" />Новый диалог</button>{historyList}</div>
        <div className={`dashboard-receive-message ${dialog.length === 0 ? "is-empty" : ""}`} ref={chatRef} role="log" aria-label="Диалог со СберГидом" aria-busy={isStreaming}>
          {dialog.length === 0 ? <section className="welcome">
            <div className="welcome-symbol"><Icon name="sparkle" size={35} /></div>
            <h1>Финансы проще.<br /><span>Вместе со СберГидом.</span></h1>
            <div className="suggestions">{suggestions.map(item => <button key={item.title} className="suggestion" onClick={() => { setInput(item.prompt); inputRef.current?.focus(); }}><span className="suggestion-icon"><Icon name={item.icon} size={23} /></span><strong>{item.title}</strong><span>{item.detail}</span><span className="suggestion-arrow"><Icon name="chevron" size={16} /></span></button>)}</div>
          </section> : <div className="messages-content">{dialog.map(renderMessage)}</div>}
        </div>
        <footer className="composer-footer"><div className="composer-container">
          <div className={`dashboard-send-message ${voiceState === "recording" ? "is-recording" : ""}`}>
            <textarea ref={inputRef} id="message-input" className="dashboard-send-message-input" rows={1} placeholder="Сообщение СберГиду…" value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); startStream(); } }} aria-label="Сообщение СберГиду" />
            <button type="button" className={`mic-button ${voiceState === "recording" ? "recording" : ""}`} onClick={() => void handleMicClick()} disabled={isStreaming || isMakingDecision || voiceState === "waiting"} aria-label={voiceState === "recording" ? "Остановить запись" : "Записать голосовую команду"} title="Голосовое сообщение"><Icon name={voiceState === "recording" ? "stop" : "mic"} size={22} /></button>
            <button type="button" className={`send-button ${isStreaming ? "is-streaming" : ""}`} onClick={isStreaming ? stopStream : startStream} disabled={isMakingDecision || voiceState !== "idle" || (!isStreaming && !input.trim())} aria-label={isStreaming ? "Остановить ответ" : "Отправить"} title={isStreaming ? "Остановить ответ" : "Отправить сообщение"}><Icon name={isStreaming ? "stop" : "arrow"} size={23} /></button>
          </div>
          {voiceStatus && <p className="voice-status" role="status">{voiceStatus}</p>}
        </div></footer>
      </main>
    </div>
  );
};

export default ChatStream;
