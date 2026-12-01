import { ReactNode } from "react";
import { ClarificationButtons } from "./ClarificationButton";
import { JsonTree } from "./CollapsibleJson";
import "./RenderAgentJson.css"

export function renderAgentJson(json: any, i: number, setInput: any) {
  console.log("RenderAgentJson", json);
  if (json.status === "clarification_required") {
    return (<>
      <div className="agent-avatar warning">❓</div>
      <div className="agent-clarification">
        <div>
          <strong>Требуется уточнение:</strong><br/>
          <span className="missing-field">Отсутствует поле: {json.missing_field}</span>
          <p>{json.question}</p>
        </div>
        <ClarificationButtons
          field={json.missing_field}
          onSelect={(value) => {
            setInput(value);
          }}
        />
      </div>
    </>);
  }

  if (json?.intent) {
    return (<>
      <div className="agent-avatar info">🧠</div>
      <div className="agent-json-card" key={i}>
        <JsonTree data={json} />
      </div>
    </>);
  }

  if (json?.parameters) {
    const params = json.parameters;

    return (
      <div className="agent-json-card">
        <h3>{json.intent}</h3>
        <div className="agent-json-action">Действие: <strong>{json.action}</strong></div>
        <div className="agent-json-entity">Объект: <strong>{json.entity}</strong></div>

        <h4>Параметры</h4>
        <ul>
          {Object.entries(params).map(([key, value]) => (
            <li key={key}>
              <span className="param-key">{key}:</span>{" "}
              <span className="param-value">{value as ReactNode ?? "—"}</span>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  return <div className="agent-text">{JSON.stringify(json)}</div>;
}
