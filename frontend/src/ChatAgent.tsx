import React, { useState } from "react";

export default function ChatAgent() {
  const [messages, setMessages] = useState<{ role: string; text: string }[]>([]);
  const [input, setInput] = useState("");

  const sendMessage = async () => {
    if (!input.trim()) return;

    const userMessage = { role: "user", text: input };
    setMessages((m) => [...m, userMessage]);
    setInput("");

    const res = await fetch("http://127.0.0.1:8000/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: input }),
    });
    const data = await res.json();

    if (data.type === "json") {
      // пример интеграции с бизнес-операцией
      console.log("Выполняем платеж:", data.data);
      setMessages((m) => [
        ...m,
        { role: "assistant", text: "Платеж готов к выполнению!" },
      ]);
    } else {
      setMessages((m) => [...m, { role: "assistant", text: data.text }]);
    }
  };

  return (
    <div className="chat">
      <div className="messages">
        {messages.map((m, i) => (
          <div key={i}>
            <b>{m.role === "user" ? "Вы:" : "Агент:"}</b> {m.text}
          </div>
        ))}
      </div>
      <div className="input">
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && sendMessage()}
        />
      </div>
    </div>
  );
}
