interface ForecastRow {
  date: string | null;
  direction: "income" | "expense";
  amount: string;
  balance: string;
  shortfall: boolean;
}

export interface Forecast {
  currency: "BYN";
  rows: ForecastRow[];
}

const amountFormat = new Intl.NumberFormat("ru-BY", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function ForecastTable({ forecast }: { forecast: Forecast }) {
  if (!forecast.rows.length) return null;
  return (
    <div className="forecast-table-wrapper">
      <table className="forecast-table">
        <caption>Движение средств, {forecast.currency}</caption>
        <thead>
          <tr><th scope="col">Дата</th><th scope="col">Операция</th><th scope="col">Остаток</th></tr>
        </thead>
        <tbody>
          {forecast.rows.map((row, index) => (
            <tr key={index} className={row.shortfall ? "forecast-shortfall" : undefined}>
              <td>{row.date?.split("-").reverse().join(".") ?? "Без даты"}</td>
              <td>{row.direction === "income" ? "+" : "−"}{amountFormat.format(Number(row.amount))}</td>
              <td>{amountFormat.format(Number(row.balance))}{row.shortfall && " · дефицит"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
