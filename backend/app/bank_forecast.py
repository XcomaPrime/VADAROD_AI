import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import httpx
from fastapi import Request

from app import bank_history as history
from app.agent.bank_tools import ForecastOperation
from app.bank_context import SessionValues, audit, remember_reason
from app.bank_directory import DEFAULT_ACCOUNT, bank_failure, bank_recovery, fetch_balance, fetch_profile, find_counterparties
from app.bank_payment import AMOUNT, MINSK


FORECAST_COMMAND = re.compile(
    r"(?:прогноз(?=\s+(?:на|до|с|по)\b|[;.!?]|\s*$)"
    r"|хватит\s+(?:ли|денег|средств|на)\b|достаточно ли\b|сколько\s+остан\w*\b|остаток\s+после\b)"
)
FINANCIAL_TOPIC = re.compile(r"\b(?:денег|средств|плат[её]ж|списа|расход|поступ|byn)\w*\b")
BALANCE_ONLY = re.compile(r"(?:покажи(?:те)?|какой|проверь(?:те)?)\s+(?:текущий\s+)?(?:баланс|остаток)"
                          r"(?:\s+(?:на|по)\s+сч[её]т[уе]\s+\d{1,2})?[.!?]?$")
AMOUNT_TOKEN = re.compile(r"(?<![\w.,])(?P<amount>(?:[-−–—+]\s*)?[0-9](?:[0-9., \u00a0\u202f]*[0-9])?)\s*byn\b")
AMOUNT_FORMAT = re.compile(r"(?:[0-9]{1,12}|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,3})(?:[.,][0-9]{1,2})?")
INCOMING = re.compile(r"поступ\w*|зачисл\w*|получ[уа]\w*|доход\w*")
OUTGOING = re.compile(r"спиш\w*|списан\w*|потрач\w*|заплач\w*|заплат\w*|оплач\w*|оплат\w*|расход\w*|плат[её]ж\w*")
ACCOUNT_REFERENCE = re.compile(r"\b(?:со?\s+сч[её]та|(?:на|по)\s+сч[её]т[уе])\s+(\d{1,2})\b")
DOCUMENT_REFERENCE = re.compile(r"[№#]\s*(\d{8})(?!\d)")
WINDOW = re.compile(rf"\b(?:с\s+({history.DATE_TOKEN.pattern})\s+)?(?:до|по)\s+({history.DATE_TOKEN.pattern})")
DAY_WINDOW = re.compile(rf"\bпрогноз\s+на\s+({history.DATE_TOKEN.pattern})")
RELATIVE_WINDOW = re.compile(r"\bдо конца (месяца|года)\b")
RELATIVE_DAY = re.compile(r"\b(сегодня|завтра|послезавтра)\b")
RELATIVE_DAYS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}


class UnstructuredForecast(ValueError):
    pass


@dataclass(frozen=True)
class ForecastPlan:
    account: str
    start: date | None
    end: date | None
    events: tuple[tuple[bool, Decimal, date | None], ...]
    assumption: str


forecast_plans = SessionValues("forecast_plan", ForecastPlan)


def money(value: Decimal):
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " BYN"


def cash_flow(balance, events):
    # Unscheduled payments can fall before any dated flow. Credits are
    # available only after those flows in the conservative scenario.
    ordered = sorted(events, key=lambda event: (
        event[2] or (date.max if event[0] else date.min), event[0],
    ))
    minimum = balance
    first_shortfall = None
    rows = []
    for incoming, amount, day in ordered:
        balance += amount if incoming else -amount
        minimum = min(minimum, balance)
        row = {
            "date": day.isoformat() if day else None,
            "direction": "income" if incoming else "expense",
            "amount": f"{amount:.2f}",
            "balance": f"{balance:.2f}",
            "shortfall": balance < 0,
        }
        if balance < 0 and first_shortfall is None:
            first_shortfall = row
        rows.append(row)
    return rows, minimum, first_shortfall


def horizon(text: str):
    today = datetime.now(MINSK).date()
    start, end = None, None
    windows = [*WINDOW.finditer(text), *DAY_WINDOW.finditer(text), *RELATIVE_WINDOW.finditer(text)]
    month = history.MONTH_TOKEN.search(text)
    if month and re.search(r"\b(?:на|за)\s+$", text[:month.start()]):
        windows.append(month)
    if len(windows) > 1:
        raise ValueError("Укажите один период прогноза.")
    if windows:
        window = windows[0]
        try:
            if window.re is WINDOW:
                start = history.parse_period(window[1])[0] if window[1] else None
                end = history.parse_period(window[2])[0]
            elif window.re is DAY_WINDOW:
                start, end = history.parse_period(window[1])
            elif window.re is RELATIVE_WINDOW:
                end = (date(today.year, today.month, monthrange(today.year, today.month)[1])
                       if window[1] == "месяца" else date(today.year, 12, 31))
            else:
                start, end = history.parse_period(window[0])
                if end >= today:
                    start = max(start, today)
        except ValueError as error:
            raise ValueError("Проверьте календарные даты периода.") from error
        text = text[:window.start()] + " " + text[window.end():]
    elif re.search(r"\b(?:до|по)\s+(?:конца|\d{1,2}[.\-/])", text):
        raise ValueError("Укажите конец периода в формате ДД.ММ.ГГГГ.")
    if (end and end < today) or (start and (start < today or start > end)):
        raise ValueError("Укажите будущий период от ранней даты к поздней.")
    return today, start, end, text


def parse_amount(raw: str):
    if not AMOUNT_FORMAT.fullmatch(raw):
        raise ValueError(f"Проверьте сумму {raw} BYN. Нужна положительная сумма с точностью до копеек.")
    amount = Decimal(re.sub(r"\s", "", raw).replace(",", "."))
    if amount <= 0:
        raise ValueError("Каждая сумма операции должна быть больше нуля.")
    return amount


def structured_events(text: str, today: date, operations: list[ForecastOperation]):
    text = DOCUMENT_REFERENCE.sub(" ", ACCOUNT_REFERENCE.sub(" ", text))
    amounts = [parse_amount(item["amount"]) for item in AMOUNT_TOKEN.finditer(text)]
    dates = set(history.DATE_TOKEN.findall(text) + RELATIVE_DAY.findall(text))
    if re.search(r"\d", history.DATE_TOKEN.sub(" ", AMOUNT_TOKEN.sub(" ", text))):
        raise ValueError("Укажите BYN рядом с каждой суммой и проверьте цифры.")
    model_dates = {operation.day.casefold().strip() for operation in operations if operation.day}
    if (not operations or [parse_amount(item.amount.strip()) for item in operations] != amounts
            or model_dates != dates):
        raise ValueError("Не удалось сопоставить даты и суммы. Укажите каждую операцию отдельной строкой.")
    clauses = [clause for clause in re.split(r"[;\n]|,(?=\s)", text) if AMOUNT_TOKEN.search(clause)]
    if len(clauses) == len(operations):
        for clause, operation in zip(clauses, operations, strict=True):
            clause_dates = set(history.DATE_TOKEN.findall(clause) + RELATIVE_DAY.findall(clause))
            if len(clause_dates) == 1 and (operation.day or "").casefold().strip() not in clause_dates:
                raise ValueError("Дата операции не совпала с указанной рядом с суммой. Проверьте вводные.")
            # Cross-check direction only when the source has one clear cue for one amount.
            if len(list(AMOUNT_TOKEN.finditer(clause))) == 1:
                income = bool(INCOMING.search(clause))
                expense = bool(OUTGOING.search(clause))
                if income != expense and income != (operation.direction == "income"):
                    raise ValueError("Не удалось подтвердить тип операции. Уточните, это поступление или списание.")
    events = []
    for operation, amount in zip(operations, amounts, strict=True):
        day = operation.day.casefold().strip() if operation.day else None
        event_date = (
            today + timedelta(days=RELATIVE_DAYS[day]) if day in RELATIVE_DAYS
            else history.parse_period(day)[0] if day else None
        )
        events.append((operation.direction == "income", amount, event_date))
    return events


def planned_events(text: str, today: date):
    events = []
    incoming = False
    text = DOCUMENT_REFERENCE.sub(" ", ACCOUNT_REFERENCE.sub(" ", text))
    for clause in re.split(r"[;\n]", text):
        dates = history.DATE_TOKEN.findall(clause)
        relative_days = RELATIVE_DAY.findall(clause)
        clause = history.DATE_TOKEN.sub(" ", clause)
        clause = RELATIVE_DAY.sub(" ", clause)
        amounts = list(AMOUNT_TOKEN.finditer(clause))
        if re.search(r"\d", AMOUNT_TOKEN.sub(" ", clause)):
            raise ValueError("Укажите BYN рядом с каждой суммой и проверьте цифры.")
        date_count = len(dates) + len(relative_days)
        if date_count and (date_count != 1 or len(amounts) != 1):
            raise UnstructuredForecast("Укажите дату и сумму каждой операции в отдельной строке.")
        try:
            event_date = history.parse_period(dates[0])[0] if dates else (
                today + timedelta(days=RELATIVE_DAYS[relative_days[0]]) if relative_days else None
            )
        except ValueError as error:
            raise ValueError("Проверьте календарную дату операции.") from error
        previous = 0
        for match in amounts:
            prefix = clause[previous:match.start()]
            moves = [(item.start(), flag) for pattern, flag in ((INCOMING, True), (OUTGOING, False))
                     for item in pattern.finditer(prefix)]
            if moves:
                incoming = max(moves)[1]
            amount = parse_amount(match["amount"])
            events.append((incoming, amount, event_date))
            previous = match.end()
    return events


async def respond_to_forecast(prompt: str, request: Request, session_id: UUID | None, simulate_failure: bool,
                              *, from_tool=False, current_balance=False, source_ids=(),
                              operations: list[ForecastOperation] | None = None,
                              extend_previous=False, check_repeat=False):
    text = prompt.casefold()
    balance_only = current_balance or BALANCE_ONLY.fullmatch(text.strip())
    direct_forecast = FORECAST_COMMAND.match(text.strip()) and FINANCIAL_TOPIC.search(text)
    if not (from_tool or balance_only or source_ids or direct_forecast):
        return None

    def finish(reply, reason):
        remember_reason(session_id, reason)
        return {"text": reply}

    if re.search(r"\b(?:usd|eur|rub|доллар\w*|евро|российск\w*\s+руб\w*)\b", text):
        return finish("Для этого демо укажите суммы в BYN.", "Демо-счёт ведётся в BYN. Курс и правило конвертации не заданы.")
    try:
        today, start, end, event_text = horizon(text)
        events = (structured_events(event_text, today, operations) if operations else planned_events(event_text, today))
    except UnstructuredForecast as error:
        if not from_tool and not source_ids:
            return None
        return finish(str(error), f"Прогноз остановлен при проверке вводных. {error}")
    except ValueError as error:
        return finish(str(error), f"Прогноз остановлен при проверке вводных. {error}")
    previous_plan = forecast_plans.get(session_id) if extend_previous else None
    if extend_previous:
        if previous_plan is None:
            return finish("Сначала рассчитайте прогноз. Затем укажите, какую операцию добавить.",
                          "В этой сессии нет рассчитанного прогноза для дополнения.")
        if not events:
            return finish("Укажите сумму и дату операции для дополнения прогноза.",
                          "Новая операция не указана. Предыдущий прогноз сохранён.")
        if start is None and end is None:
            start, end = previous_plan.start, previous_plan.end
        if end and end < today:
            return finish("Период предыдущего прогноза закончился. Укажите новый горизонт.",
                          "Новые операции не добавлены к завершившемуся периоду.")
        events = [*previous_plan.events, *events]
    period = (f"с {start:%d.%m.%Y} по {end:%d.%m.%Y}" if start
              else f"до {end:%d.%m.%Y}" if end else "после указанных операций")
    assumption = previous_plan.assumption if previous_plan else ""
    try:
        account_number = previous_plan.account if previous_plan else DEFAULT_ACCOUNT
        requested_account = ACCOUNT_REFERENCE.search(text)
        if requested_account:
            accounts = (await fetch_profile(request))["accounts"]
            choice = int(requested_account[1])
            if not 1 <= choice <= len(accounts):
                return finish(f"Выберите счёт от 1 до {len(accounts)}.", "Указанного счёта нет в профиле демо-клиента.")
            account_number = accounts[choice - 1]
        if not account_number:
            return finish("По этому клиенту нет доступного баланса. Выберите другой счёт или демо-профиль.",
                          "В исходных материалах не удалось сопоставить доступный счёт с балансом клиента.")
        balance = Decimal((await fetch_balance(request, simulate_failure, account_number))["balance"])
        if source_ids:
            documents = {document["id"]: document for document in await history.fetch_history(request, simulate_failure)}
            if any(doc_id not in documents for doc_id in source_ids):
                return finish("Часть найденных документов уже недоступна. Повторите поиск перед прогнозом.",
                              "Не все документы поиска доступны для сверки суммы. Расчёт остановлен.")
            events = [(False, Decimal(history.attributes(documents[doc_id])[AMOUNT]), None) for doc_id in source_ids]
            assumption = "Допущение: один будущий повтор каждого найденного платежа: " + ", ".join(f"№{i}" for i in source_ids) + "."
        elif not events and (check_repeat or re.search(r"\b(?:повтор\w*|снова|ещ[её] раз)\b", text)):
            unps = await find_counterparties(request, text)
            document_number = DOCUMENT_REFERENCE.search(text)
            if not document_number and not unps and history.explicit_parties(text):
                return finish("Контрагент не найден. Уточните имя или укажите номер платежа.",
                              "Справочник не подтвердил явно указанного получателя для проверки повтора.")
            refers_to_selected = re.search(
                r"\bповтор\w*\s+(?:этого|найденного)\s+плат[её]жа[.!?,\s]*$",
                ACCOUNT_REFERENCE.sub(" ", event_text),
            )
            previous = history.searches.get(session_id, history.Search())
            selected = int(document_number[1]) if document_number else (
                previous.selected_document_id if refers_to_selected or (check_repeat and not unps) else None
            )
            if not selected and not unps:
                return finish("Уточните контрагента или укажите номер исходного платежа.",
                              "Сумму для повтора нельзя взять из истории без известного контрагента или выбранного документа.")
            documents = await history.fetch_history(request, simulate_failure)
            matches = [
                document for document in documents
                if (not unps or history.attributes(document)["COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER"] in unps)
                and (selected is None or document["id"] == selected)
            ]
            if not matches:
                return finish("Исходный платёж не найден. Укажите другой номер или уточните контрагента.",
                              "API истории не вернул подходящий исполненный платёж.")
            if check_repeat and len(matches) > 1 and "последн" not in text:
                return finish("Нашлось несколько платежей. Какой номер проверить?",
                              "Выбор конкретной операции нужен, чтобы взять её сумму из истории.")
            document = max(matches, key=lambda item: (history.execution_time(item), item["id"]))
            events = [(False, Decimal(history.attributes(document)[AMOUNT]), None)]
            assumption = f"Допущение: один будущий повтор платежа №{document['id']} на ту же сумму из API истории."
    except httpx.HTTPError as error:
        code, status = bank_failure(error)
        if code == 404 and isinstance(error, httpx.HTTPStatusError) and error.response.url.path.endswith("/balance"):
            return finish("Для выбранного счёта нет подтверждённого остатка. Выберите другой счёт.",
                          f"API баланса вернул {status}. Без исходного остатка прогноз не рассчитан.")
        return finish(f"Не удалось получить банковские данные для прогноза. {bank_recovery(code)}",
                       f"Вызов локального API завершился ошибкой ({status}). Надёжный прогноз сейчас недоступен.")

    if balance_only:
        reason = f"Локальный API баланса вернул {money(balance)} по счёту •••• {account_number[-4:]}."
        remember_reason(session_id, reason, topic="balance", amount_source=reason)
        return {"text": f"Доступный остаток на демо-счёте •••• {account_number[-4:]} — {money(balance)}."}
    if not events:
        message = (f"Доступный остаток — {money(balance)}. "
                   "Для прогноза укажите будущий расход или поступление с суммой в BYN либо платёж, который планируете повторить.")
        return finish(message, "API вернул остаток, но в демо нет календаря будущих операций. Без вводных остаток спрогнозировать нельзя.")

    first_day = max(today, start or today)
    included = [(incoming, amount, day) for incoming, amount, day in events
                if day is None or (first_day <= day and (end is None or day <= end))]
    skipped = len(events) - len(included)
    income = sum((amount for incoming, amount, _ in included if incoming), Decimal(0))
    expenses = sum((amount for incoming, amount, _ in included if not incoming), Decimal(0))
    result = balance + income - expenses
    rows, minimum, first_shortfall = cash_flow(balance, included)
    if not included:
        verdict = f"В заданном периоде нет указанных операций. Остаток составит {money(result)}."
    elif minimum < 0:
        date_label = (first_shortfall["date"] or "дата не указана"
                      if first_shortfall else "на начало периода")
        verdict = (
            f"Возможен кассовый разрыв ({date_label}). Максимальный дефицит: {money(-minimum)}.\n"
            + (f"На конец периода не хватает {money(-result)}." if result < 0
               else f"Итоговый остаток: {money(result)}.")
        )
    else:
        verdict = f"На учтённые списания хватает. Останется {money(result)}."
    timeline = "\n".join(
        f"{row['date'] or 'Без даты'} · "
        f"{'+' if row['direction'] == 'income' else '−'}{money(Decimal(row['amount']))}"
        f" → {money(Decimal(row['balance']))}"
        for row in rows
    )
    calculation = (
        f"Прогноз {period}.\n"
        f"Текущий остаток из API: {money(balance)} (счёт •••• {account_number[-4:]}).\n"
        f"Учтённые поступления: {money(income)}. Списания: {money(expenses)}.\n"
        f"{money(balance)} + {money(income)} − {money(expenses)} = {money(result)}.\n"
        + (f"Движение средств:\n{timeline}\n" if timeline else "")
        + f"Минимальный прогнозный остаток: {money(minimum)}.\n"
        f"{verdict}\n"
        + (assumption + "\n" if assumption else "Суммы будущих операций взяты из запроса.\n")
        + (f"Операций вне периода не учтено: {skipped}.\n" if skipped else "")
        + ("Консервативное допущение: списания раньше поступлений в один день. "
           "Расходы без даты учтены в начале периода, поступления без даты — в конце.\n"
           if included else "")
        + "Прочие будущие операции и комиссии в расчёт не включены."
    )
    audit("forecast.calculated", resultCount=len(rows), status="shortfall" if minimum < 0 else "sufficient",
          initialBalance=f"{balance:.2f}", finalBalance=f"{result:.2f}", minimumBalance=f"{minimum:.2f}",
          maximumShortfall=f"{max(-minimum, Decimal(0)):.2f}",
          shortfallDate=first_shortfall["date"] if first_shortfall else None)
    if session_id is not None:
        forecast_plans[session_id] = ForecastPlan(account_number, start, end, tuple(events), assumption)
    sources = (
        f"Начальный остаток {money(balance)} взят из API баланса. "
        f"Учтены поступления {money(income)} и списания {money(expenses)}. "
        + (assumption if assumption else "Суммы будущих операций взяты из реплик пользователя.")
        + ("" if not extend_previous else " Новые операции добавлены к сохранённому прогнозу этой сессии.")
    )
    remember_reason(session_id, f"{sources} Остаток считался последовательно по датам операций. {verdict}",
                    topic="forecast", amount_source=f"{sources} Итоговый остаток {money(result)} получен расчётом.")
    return {"text": calculation, "forecast": {
        "currency": "BYN",
        "initialBalance": f"{balance:.2f}",
        "minimumBalance": f"{minimum:.2f}",
        "finalBalance": f"{result:.2f}",
        "firstShortfall": first_shortfall,
        "maximumShortfall": f"{max(-minimum, Decimal(0)):.2f}",
        "rows": rows,
    }}
