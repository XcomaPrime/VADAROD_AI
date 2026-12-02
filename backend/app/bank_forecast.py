import re
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import httpx
from fastapi import Request

from app import bank_history as history
from app.bank_context import remember_reason
from app.bank_directory import DEFAULT_ACCOUNT, fetch_balance, fetch_profile, find_counterparties
from app.bank_payment import AMOUNT, MINSK


FORECAST = re.compile(r"\b(?:прогноз\w*|хватит|достаточно ли|сколько\s+остан\w*|остаток\s+после)\b")
BALANCE_ONLY = re.compile(r"(?:покажи(?:те)?|какой|проверь(?:те)?)\s+(?:текущий\s+)?(?:баланс|остаток)"
                          r"(?:\s+(?:на|по)\s+сч[её]т[уе]\s+\d{1,2})?[.!?]?$")
AMOUNT_TOKEN = re.compile(r"(?<![\w.,])(?P<amount>(?:[-−–—+]\s*)?[0-9](?:[0-9., \u00a0\u202f]*[0-9])?)\s*byn\b")
AMOUNT_FORMAT = re.compile(r"(?:[0-9]{1,12}|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,3})(?:[.,][0-9]{1,2})?")
INCOMING = re.compile(r"поступ\w*|зачисл\w*|получ[уа]\w*|доход\w*")
OUTGOING = re.compile(r"спиш\w*|списан\w*|потрач\w*|заплачу|оплач\w*|расход\w*|плат[её]ж\w*")
ACCOUNT_REFERENCE = re.compile(r"\b(?:со?\s+сч[её]та|(?:на|по)\s+сч[её]т[уе])\s+(\d{1,2})\b")
DOCUMENT_REFERENCE = re.compile(r"[№#]\s*(\d{8})(?!\d)")
WINDOW = re.compile(rf"\b(?:с\s+({history.DATE_TOKEN.pattern})\s+)?(?:до|по)\s+({history.DATE_TOKEN.pattern})")
DAY_WINDOW = re.compile(rf"\bпрогноз\s+на\s+({history.DATE_TOKEN.pattern})")
RELATIVE_WINDOW = re.compile(r"\bдо конца (месяца|года)\b")


def money(value: Decimal):
    return f"{value:,.2f}".replace(",", " ").replace(".", ",") + " BYN"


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


def planned_events(text: str):
    events = []
    incoming = False
    text = DOCUMENT_REFERENCE.sub(" ", ACCOUNT_REFERENCE.sub(" ", text))
    for clause in re.split(r"[;\n]", text):
        dates = history.DATE_TOKEN.findall(clause)
        clause = history.DATE_TOKEN.sub(" ", clause)
        amounts = list(AMOUNT_TOKEN.finditer(clause))
        if re.search(r"\d", AMOUNT_TOKEN.sub(" ", clause)):
            raise ValueError("Укажите BYN рядом с каждой суммой и проверьте цифры.")
        if dates and (len(dates) != 1 or len(amounts) != 1):
            raise ValueError("Укажите дату и сумму каждой операции в отдельной строке.")
        try:
            event_date = history.parse_period(dates[0])[0] if dates else None
        except ValueError as error:
            raise ValueError("Проверьте календарную дату операции.") from error
        previous = 0
        for match in amounts:
            prefix = clause[previous:match.start()]
            moves = [(item.start(), flag) for pattern, flag in ((INCOMING, True), (OUTGOING, False))
                     for item in pattern.finditer(prefix)]
            if moves:
                incoming = max(moves)[1]
            raw = match["amount"]
            if not AMOUNT_FORMAT.fullmatch(raw):
                raise ValueError(f"Проверьте сумму {raw} BYN. Нужна положительная сумма с точностью до копеек.")
            amount = Decimal(re.sub(r"\s", "", raw).replace(",", "."))
            if amount <= 0:
                raise ValueError("Каждая сумма операции должна быть больше нуля.")
            events.append((incoming, amount, event_date))
            previous = match.end()
    return events


async def respond_to_forecast(prompt: str, request: Request, session_id: UUID | None, simulate_failure: bool, *, from_tool=False):
    text = prompt.casefold()
    balance_only = BALANCE_ONLY.fullmatch(text.strip())
    if not (from_tool or balance_only or FORECAST.search(text)):
        return None

    def finish(reply, reason):
        remember_reason(session_id, reason)
        return {"text": reply}

    if re.search(r"\b(?:usd|eur|rub|доллар\w*|евро|российск\w*\s+руб\w*)\b", text):
        return finish("Для этого демо укажите суммы в BYN.", "Демо-счёт ведётся в BYN. Курс и правило конвертации не заданы.")
    try:
        today, start, end, event_text = horizon(text)
        events = planned_events(event_text)
    except ValueError as error:
        return finish(str(error), f"Прогноз остановлен при проверке вводных. {error}")
    period = (f"с {start:%d.%m.%Y} по {end:%d.%m.%Y}" if start
              else f"до {end:%d.%m.%Y}" if end else "после указанных операций")
    assumption = ""
    try:
        account_number = DEFAULT_ACCOUNT
        requested_account = ACCOUNT_REFERENCE.search(text)
        if requested_account:
            accounts = (await fetch_profile(request))["accounts"]
            choice = int(requested_account[1])
            if not 1 <= choice <= len(accounts):
                return finish(f"Выберите счёт от 1 до {len(accounts)}.", "Указанного счёта нет в профиле демо-клиента.")
            account_number = accounts[choice - 1]
        balance = Decimal((await fetch_balance(request, simulate_failure, account_number))["balance"])
        if not events and re.search(r"\b(?:повтор\w*|снова|ещ[её] раз)\b", text):
            unps = await find_counterparties(request, text)
            document_number = DOCUMENT_REFERENCE.search(text)
            refers_to_selected = re.search(
                r"\bповтор\w*\s+(?:этого|найденного)\s+плат[её]жа[.!?,\s]*$",
                ACCOUNT_REFERENCE.sub(" ", event_text),
            )
            previous = history.searches.get(session_id, history.Search())
            selected = int(document_number[1]) if document_number else (
                previous.selected_document_id if refers_to_selected else None
            )
            if not selected and not unps:
                return finish("Уточните контрагента или укажите номер исходного платежа.",
                              "Сумму для повтора нельзя взять из истории без известного контрагента или выбранного документа.")
            if selected or unps:
                documents = await history.fetch_history(request, simulate_failure)
                matches = [
                    document for document in documents
                    if (not unps or history.attributes(document)["COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER"] in unps)
                    and ((unps and not document_number) or document["id"] == selected)
                ]
                if matches:
                    document = max(matches, key=lambda item: (history.execution_time(item), item["id"]))
                    events = [(False, Decimal(history.attributes(document)[AMOUNT]), None)]
                    assumption = f"Допущение: один будущий повтор платежа №{document['id']} на ту же сумму."
    except httpx.HTTPError as error:
        status = f"HTTP {error.response.status_code}" if isinstance(error, httpx.HTTPStatusError) else "ошибка соединения"
        return finish("Не удалось получить банковские данные для прогноза. Повторите запрос позже.",
                      f"Вызов локального API завершился ошибкой ({status}). Надёжный прогноз сейчас недоступен.")

    if balance_only:
        return finish(f"Доступный остаток на демо-счёте •••• {account_number[-4:]} — {money(balance)}.",
                      f"Локальный API баланса вернул {money(balance)} по счёту демо-клиента.")
    if not events:
        message = (f"Доступный остаток — {money(balance)}. "
                   "Для прогноза укажите будущий расход или поступление с суммой в BYN либо платёж, который планируете повторить.")
        return finish(message, "API вернул остаток, но в демо нет календаря будущих операций. Без вводных остаток спрогнозировать нельзя.")

    included = [(incoming, amount, day) for incoming, amount, day in events
                if day is None or ((start or today) <= day and (end is None or day <= end))]
    skipped = len(events) - len(included)
    income = sum((amount for incoming, amount, _ in included if incoming), Decimal(0))
    expenses = sum((amount for incoming, amount, _ in included if not incoming), Decimal(0))
    result = balance + income - expenses
    if not included:
        verdict = f"В заданном периоде нет указанных операций. Остаток составит {money(result)}."
    else:
        verdict = (f"На учтённые списания хватает. Останется {money(result)}."
                   if result >= 0 else f"На учтённые списания не хватает {money(-result)}.")
    calculation = (
        f"Прогноз {period}.\n"
        f"Текущий остаток из API: {money(balance)} (счёт •••• {account_number[-4:]}).\n"
        f"Учтённые поступления: {money(income)}. Списания: {money(expenses)}.\n"
        f"{money(balance)} + {money(income)} − {money(expenses)} = {money(result)}.\n"
        f"{verdict}\n"
        + (assumption + "\n" if assumption else "Суммы будущих операций взяты из запроса.\n")
        + (f"Операций вне периода не учтено: {skipped}.\n" if skipped else "")
        + ("Операции без даты считаются запланированными в заданном периоде.\n"
           if end and any(day is None for _, _, day in included) else "")
        + "Прочие будущие операции и комиссии в расчёт не включены."
    )
    return finish(calculation, calculation)
