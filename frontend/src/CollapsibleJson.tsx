import React, { useState } from "react";

export const JsonTree: React.FC<{ data: unknown; level?: number }> = ({ data, level = 0 }) => {
  const indent = { marginLeft: level * 12 };

  if (typeof data !== "object" || data === null) {
    return <span className="json-value">{String(data)}</span>;
  }

  if (Array.isArray(data)) {
    return (
      <div style={indent}>
        [<br />
        {data.map((item, i) => (
          <div key={i}>
            <JsonTree data={item} level={level + 1} />
            {i < data.length - 1 && ","}
          </div>
        ))}
        {"]"}
      </div>
    );
  }

  return (
    <div style={indent}>
      {"{"}
      {Object.entries(data).map(([key, value], index, arr) => (
        <JsonNode key={key} name={key} value={value} level={level} isLast={index === arr.length - 1} />
      ))}
      {"}"}
    </div>
  );
};

const JsonNode: React.FC<{ name: string; value: unknown; level: number; isLast: boolean }> = ({
  name,
  value,
  level,
  isLast
}) => {
  const [open, setOpen] = useState(true);
  const isObject = typeof value === "object" && value !== null;

  return (
    <div style={{ marginLeft: 12 }}>
      <div className="json-node" onClick={() => isObject && setOpen(!open)}>
        {isObject && <span className="json-toggle">{open ? "▼" : "▶"}</span>}
        <span className="json-key">{name}: </span>
        {!isObject && <span className="json-value">{String(value ?? "—")}</span>}
        {!isLast && <span>,</span>}
      </div>

      {isObject && open && (
        <div className="json-children">
          <JsonTree data={value} level={level + 2} />
        </div>
      )}
      
    </div>
  );
};
