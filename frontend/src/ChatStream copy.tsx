import React, { useState, useRef } from "react";
import './ChatStream.css';

interface IMessages {
  type: string;
  text: string;
}

const ChatStream: React.FC = () => {
  const [dialog, setDialog] = useState<IMessages[]>([]);
  const [input, setInput] = useState('');
  // const [output, setOutput] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const eventSourceRef = useRef<EventSource | null>(null);

  const startStream = () => {
    if (!input.trim()) return;
    let newDialog = dialog.concat({ type: "user", text: input });
    newDialog = newDialog.concat({ type: "agent", text: '' });
    setDialog(newDialog);
    setIsStreaming(true);
    // setOutput("");

    // Запуск SSE
    const url = `http://127.0.0.1:8000/api/chat/stream?prompt=${encodeURIComponent(input)}`;
    const eventSource = new EventSource(url);
    eventSourceRef.current = eventSource;

    eventSource.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);
        console.log("Получен ответ:", data);
        const answer = dialog[dialog.length - 1].text + data.text;
        const newDialog = [...dialog];
        newDialog[newDialog.length - 1].text = answer;
        console.log("Новый диалог:", newDialog);
        setDialog(newDialog);
        // setOutput((prev) => prev + data.text); // посимвольное добавление
      } catch (e) {
        console.error("Ошибка парсинга:", e);
      }
    };

    eventSource.onerror = (err) => {
      console.error("Ошибка потока:", err);
      eventSource.close();
      setIsStreaming(false);
    };
  };

  const stopStream = () => {
    eventSourceRef.current?.close();
    const newDialog = dialog.concat({ type: "user", text: input });
    setDialog(newDialog);
    setIsStreaming(false);
  };

  // agent: {"status": "clarification_required", "missing_field": "source", "question": "Из какого источника будут списаны средства?"}
  // agent: { "intent": "платеж", "action": "оплатить", "entity": "интернет", "parameters": { "account": "зарплатная карта", "amount": 200, "currency": 933, "recipient": "интернет-провайдер", "period": null, "extra": null }
  const showDialog = (dialog: IMessages[]) => {
    if (dialog.length === 0) return <span>Ответ появится здесь...</span>;
    return dialog.map((item, index) => <div className={item.type} key={index}>{item.text}</div>);
  }

  return (
    <div className="dashboard-page-wrapper">
      <div className="dashboard-receive-message">
        {showDialog(dialog)}
      </div>
      <div className='dashboard-send-message'>
        <textarea
          className="dashboard-send-message-input"
          rows={8}
          placeholder="Спрашивайте..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <button
          className="dashboard-send-message-button"
          onClick={isStreaming ? stopStream : startStream}
        >
          {isStreaming ? "Остановить" : "Отправить"}
        </button>
      </div>
    </div>
  );
};

export default ChatStream;
