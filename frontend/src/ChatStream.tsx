import React, { useState, useRef, useEffect } from "react";
import './ChatStream.css';
import { renderAgentJson } from "./RenderAgentJson";
import { speak } from "./VoiceOver";

interface IMessage {
  type: "user" | "agent";
  text: string;
  json?: any;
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
  const [input, setInput] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const eventSourceRef = useRef<EventSource | null>(null);
  const chatRef = useRef<HTMLDivElement | null>(null);

  const [isRecording, setIsRecording] = useState(false);
  const recognitionRef = useRef<SpeechRecognition | null>(null);

  const handleMicClick = () => {
    if (isRecording) {
      stopRecording();
    } else {
      startRecording();
    }
  };

  const startRecording = () => {
    try {
      const SpeechRecognition =
        (window as any).SpeechRecognition ||
        (window as any).webkitSpeechRecognition;

      if (!SpeechRecognition) {
        alert("Speech recognition не поддерживается вашим браузером!");
        return;
      }

      const recognition = new SpeechRecognition();
      recognitionRef.current = recognition;

      recognition.lang = "ru-RU";
      recognition.interimResults = true;
      recognition.continuous = false;

      recognition.onstart = () => {
        setIsRecording(true);
        console.log("🎤 Recording started...");
      };

      recognition.onerror = (e: any) => {
        console.error("Speech recognition error:", e);
        stopRecording();
      };

      recognition.onend = () => {
        console.log("Recording ended");
        setIsRecording(false);
      };

      recognition.onresult = (event: any) => {
        let transcript = "";
        for (let i = event.resultIndex; i < event.results.length; i++) {
          transcript += event.results[i][0].transcript;
        }
        setInput(transcript);
      };

      recognition.start();

      recognition.onend = () => {
        setIsRecording(false);
        if (input.trim()) startStream();
      };
    } catch (error) {
      console.error("Failed start recording:", error);
      setIsRecording(false);
    }
  };

  const stopRecording = () => {
    if (recognitionRef.current) {
      recognitionRef.current.stop();
    }
    setIsRecording(false);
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
    };
  }, []);

  const parseChunk = (text: string) => {
    try {
      return JSON.parse(text);
    } catch {
      return null;
    }
  };

  const startStream = () => {
    if (!input.trim()) return;

    // Добавляем сообщение пользователя
    setDialog(prev => [...prev, { type: "user", text: input }]);

    // Создаём пустой ответ агента
    setDialog(prev => [...prev, { type: "agent", text: "", json: null }]);
    setIsStreaming(true);

    const url = `http://127.0.0.1:8000/api/chat/stream?prompt=${encodeURIComponent(input)}`;
    const es = new EventSource(url);
    eventSourceRef.current = es;

    es.onmessage = (event) => {
      if (event.data === "[DONE]") {
        es.close();
        setIsStreaming(false);
        return;
      }

      const parsed = parseChunk(event.data);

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
            text: last.text + parsed.text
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

    return <div className="agent">
      <div className="agent-avatar text">💡</div>
      <div className="agent-text-card" key={i}>
        {msg.text}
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
          >
            {isStreaming ? <span>■</span> : <span>➤</span>}
          </button>
          <button
            className={`dashboard-button ${isRecording ? "recording" : ""}`}
            onClick={handleMicClick}
            disabled={isStreaming}
          >
          🎤
          </button>
        </div>
      </div>
    </div>
  );
};

export default ChatStream;
