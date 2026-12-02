import React, { useState, useRef, useEffect } from "react";
import './ChatStream.css';
import { renderAgentJson } from "./RenderAgentJson";
import { speak } from "./VoiceOver";

interface IMessage {
  type: "user" | "agent";
  text: string;
  json?: any;
  paymentPreview?: string;
}

const ChatStream: React.FC = () => {
  // const [dialog, setDialog] = useState<IMessage[]>([{ 
  //     type: "agent", 
  //     text: "", 
  //     json: {
  //       "intent": "платеж",
  //       "action": "перевод",
  //       "entity": "карта",
  //       "parameters": {
  //         "extra": "",
  //         "account": "карта",
  //         "amount": 1000,
  //         "currency": 840,
  //         "recipient": "жене",
  //         "period": null
  //       }
  //     }}, { 
  //     type: "agent", 
  //     text: "", 
  //     json: {
  //       "status": "clarification_required",
  //       "missing_field": "source",
  //       "question": "Подскажите, какой источник оплаты?"
  //     }}]);
  const [dialog, setDialog] = useState<IMessage[]>([]);
  const [sessionId] = useState(() => crypto.randomUUID());
  const [input, setInput] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const [activePreview, setActivePreview] = useState<string | null>(null);
  const [retryPreview, setRetryPreview] = useState<string | null>(null);
  const [isMakingDecision, setIsMakingDecision] = useState(false);
  const eventSourceRef = useRef<EventSource | null>(null);
  const chatRef = useRef<HTMLDivElement | null>(null);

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
        try {
          const response = await fetch("http://127.0.0.1:8000/api/voice/transcribe", {
            method: "POST",
            headers: { "Content-Type": audio.type },
            body: audio,
            signal: request.signal,
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.detail || "Распознавание недоступно. Попробуйте ещё раз.");
          setInput(result.text);
          setVoiceStatus("Текст готов. Проверьте его и нажмите «Отправить».");
        } catch (error) {
          if (!request.signal.aborted) {
            setVoiceStatus(error instanceof Error && !(error instanceof TypeError)
              ? error.message : "Не удалось связаться с локальным распознаванием.");
          }
        } finally {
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
      const response = await fetch(`http://127.0.0.1:8000/api/chat/payment/${previewId}/decision`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sessionId, accept }),
      });
      const result = await response.json();
      setDialog(prev => [...prev, { type: "agent", text: result.text }]);
      if (result.outcome === "retry") {
        setRetryPreview(previewId);
      } else if (response.ok || response.status === 409) {
        setActivePreview(current => current === previewId ? null : current);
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
    if (!input.trim() || isStreaming || isMakingDecision) return;

    // Добавляем сообщение пользователя
    setDialog(prev => [...prev, { type: "user", text: input }]);

    // Создаём пустой ответ агента
    setDialog(prev => [...prev, { type: "agent", text: "", json: null }]);
    setIsStreaming(true);

    const query = new URLSearchParams({ prompt: input, sessionId });
    if (new URLSearchParams(window.location.search).get("demoFailure") === "true") {
      query.set("demoFailure", "true");
    }
    const url = `http://127.0.0.1:8000/api/chat/stream?${query}`;
    const es = new EventSource(url);
    eventSourceRef.current = es;

    es.onmessage = (event) => {
      if (event.data === "[DONE]") {
        es.close();
        setIsStreaming(false);
        return;
      }

      const parsed = parseChunk(event.data);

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

      // Обработка сигнала завершения
      if (parsed && parsed.end) {
        es.close();
        setIsStreaming(false);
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

    es.onerror = (error) => {
      console.error("EventSource error:", error);
      // Проверяем, не было ли это нормальное закрытие
      if (es.readyState === EventSource.CLOSED) {
        // Соединение закрыто - это может быть нормальное завершение
        setIsStreaming(false);
      } else {
        // Реальная ошибка соединения
        es.close();
        setIsStreaming(false);
        setDialog(prev => {
          // Проверяем, не было ли уже успешного ответа
          const lastMessage = prev[prev.length - 1];
          if (lastMessage && (lastMessage.json || lastMessage.text)) {
            // Уже есть ответ, не показываем ошибку
            return prev;
          }
          // Нет ответа - показываем ошибку
          return [...prev, { type: "agent", text: "Ошибка соединения с сервером" }];
        });
      }
    };

    setInput('');
  };

  const stopStream = () => {
    eventSourceRef.current?.close();
    setIsStreaming(false);
  };

  const renderMessage = (msg: IMessage, i: number) => {
    if (msg.type === "user") {
      return <div className="user" key={i}>
        <div className="user-avatar">👤</div>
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
      <div className="agent-avatar text">💡</div>
      <div className="agent-text-card">
        {msg.text}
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

  return (
    <div className="dashboard-page-wrapper">
      <div className="dashboard-receive-message" ref={chatRef}>
        {dialog.map(renderMessage)}
      </div>

      <div className="dashboard-send-message">
        <textarea
          className="dashboard-send-message-input"
          rows={6}
          placeholder="Напишите команду..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <div className="dashboard-send-button-wrapper">
          <button
            className="dashboard-button"
            onClick={isStreaming ? stopStream : startStream}
            disabled={isMakingDecision || voiceState !== "idle"}
            aria-label={isStreaming ? "Остановить ответ" : "Отправить"}
          >
            {isStreaming ? <span>■</span> : <span>➤</span>}
          </button>
          <button
            className={`dashboard-button ${voiceState === "recording" ? "recording" : ""}`}
            onClick={() => void handleMicClick()}
            disabled={isStreaming || isMakingDecision || voiceState === "waiting"}
            aria-label={voiceState === "recording" ? "Остановить запись" : "Записать голосовую команду"}
          >
          🎤
          </button>
        </div>
      </div>
      {voiceStatus && <p className="voice-status" role="status">{voiceStatus}</p>}
    </div>
  );
};

export default ChatStream;
