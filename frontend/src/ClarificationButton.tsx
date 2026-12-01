import "./ClarificationButton.css";

export const ClarificationButtons: React.FC<{
  field: string;
  onSelect: (value: string) => void;
}> = ({ field, onSelect }) => {
  const optionsMap: Record<string, string[]> = {
    account: ["зарплатная карта", "основной счет", "VISA Classic", "другая карта"],
    source: ["карта", "счет", "МТБанк-карта", "кошелёк", "другое"],
    currency: ["BYN", "USD", "EUR", "CYN", "RUB"],
  };

  const options = optionsMap[field] || ["вариант 1", "вариант 2"];

  return (
    <div className="clarification-options">
      {options.map((op) => (
        <button
          key={op}
          onClick={() => onSelect(op)}
          className="clarification-button"
        >
          {op}
        </button>
      ))}
    </div>
  );
};
