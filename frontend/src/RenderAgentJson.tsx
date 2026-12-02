import { ClarificationButtons } from "./ClarificationButton";
import "./RenderAgentJson.css";

export function renderAgentJson(json: any, i: number, setInput: (value: string) => void) {
  const avatar = <div className="agent-avatar" aria-hidden="true">С</div>;
  if (json.status === "clarification_required") {
    return <>{avatar}<div className="agent-clarification"><strong>Уточним одну деталь</strong><p>{json.question}</p><ClarificationButtons field={json.missing_field} onSelect={setInput} /></div></>;
  }
  if (json.status === "cancelled") {
    return <>{avatar}<div className="agent-text-card">Операция отменена.</div></>;
  }
  if (json.parameters) {
    const labels: Record<string, string> = { account: "Откуда", amount: "Сумма", currency: "Валюта", recipient: "Получатель", period: "Период", extra: "Дополнительно" };
    const currencies: Record<string, string> = { "933": "BYN", "840": "USD", "978": "EUR", "643": "RUB" };
    const entries = Object.entries(json.parameters).filter(([, value]) => value !== null && value !== undefined && value !== "");
    const payment = /плат[её]ж|перевод/.test(json.intent || "");
    return <>{avatar}<div className="agent-json-card" key={i}><div className="response-eyebrow">{payment ? "ПАРАМЕТРЫ ПЛАТЕЖА" : "ВАШ ЗАПРОС"}</div><h3>{payment ? "Проверим детали" : json.intent || "Данные запроса"}</h3><dl className="payment-details">{entries.map(([key, value]) => <div key={key}><dt>{labels[key] || key}</dt><dd>{key === "currency" ? currencies[String(value)] || String(value) : typeof value === "object" ? JSON.stringify(value) : String(value)}</dd></div>)}</dl>{payment && <p className="payment-note">Данные собраны. Платёж ещё не отправлен.</p>}</div></>;
  }
  return <>{avatar}<div className="agent-text-card">Не удалось разобрать ответ. Попробуйте уточнить запрос.</div></>;
}
