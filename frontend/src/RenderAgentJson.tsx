import { ClarificationButtons } from "./ClarificationButton";
import "./RenderAgentJson.css";

export function renderAgentJson(json: Record<string, unknown>, i: number, setInput: (value: string) => void) {
  const text = (value: unknown) => typeof value === "string" ? value : "";
  const avatar = <div className="agent-avatar" aria-hidden="true">С</div>;
  if (json.status === "clarification_required") {
    return <>{avatar}<div className="agent-clarification"><strong>Уточним одну деталь</strong><p>{text(json.question)}</p><ClarificationButtons field={text(json.missing_field)} onSelect={setInput} /></div></>;
  }
  if (json.status === "cancelled") {
    return <>{avatar}<div className="agent-text-card">Операция отменена.</div></>;
  }
  if (json.parameters && typeof json.parameters === "object") {
    const labels: Record<string, string> = { account: "Откуда", amount: "Сумма", currency: "Валюта", recipient: "Получатель", period: "Период", extra: "Дополнительно" };
    const currencies: Record<string, string> = { "933": "BYN", "840": "USD", "978": "EUR", "643": "RUB" };
    const entries = Object.entries(json.parameters).filter(([, value]) => value !== null && value !== undefined && value !== "");
    const payment = /плат[её]ж|перевод/.test(text(json.intent) || "");
    return <>{avatar}<div className="agent-json-card" key={i}><div className="response-eyebrow">{payment ? "ПАРАМЕТРЫ ПЛАТЕЖА" : "ВАШ ЗАПРОС"}</div><h3>{payment ? "Проверим детали" : text(json.intent) || "Данные запроса"}</h3><dl className="payment-details">{entries.map(([key, value]) => <div key={key}><dt>{labels[key] || key}</dt><dd>{key === "currency" ? currencies[String(value)] || String(value) : typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}</dl>{payment && <p className="payment-note">Данные собраны. Платёж ещё не отправлен.</p>}</div></>;
  }
  return <>{avatar}<div className="agent-text-card">Не удалось разобрать ответ. Попробуйте уточнить запрос.</div></>;
}
