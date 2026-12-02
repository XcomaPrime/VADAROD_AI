import re
from dataclasses import dataclass
from typing import Literal

from app import bank_history as history
from app.bank_context import SessionValues, audit, remember_reason
from app.bank_forecast import respond_to_forecast
from app.bank_payment import respond_to_new_payment, respond_to_payment


@dataclass(frozen=True)
class FollowUp:
    action: Literal["repeat", "forecast"]
    details: str


follow_ups = SessionValues("compound_follow_up", FollowUp)
SECOND_ACTION = re.compile(
    r"(?:[,;]\s*|\s+и\s+)(?=(?:повтор(?:и|ите)|(?:скажи(?:те)?|посчитай(?:те)?|проверь(?:те)?)\s*,?\s*хватит"
    r"|подготовь(?:те)?\s+оплат\w*)\b)", re.I,
)


async def continue_with(action, search_text, request, session, failure):
    result = history.searches.get(session, history.Search())
    if not result.matching_document_ids or (action.action == "repeat" and not result.selected_document_id):
        if result.awaiting_counterparty or result.document_ids:
            follow_ups[session] = action
        return {"text": search_text}
    follow_ups.pop(session, None)
    if action.action == "repeat":
        options = re.search(r"\bсо?\s+сч[её]та\s+\d{1,2}\b", action.details, re.I)
        prompt = f"Повтори платёж №{result.selected_document_id}" + (f" {options[0]}" if options else "")
        reply = await respond_to_payment(prompt, request, session, failure)
    else:
        account = re.search(r"\b(?:со?|на)\s+сч[её]т[ае]\s+\d{1,2}\b", action.details, re.I)
        end = re.search(rf"\b(?:до конца (?:месяца|года)|(?:до|по) {history.DATE_TOKEN.pattern})", action.details, re.I)
        forecast_prompt = "Прогноз" + (f" {end[0]}" if end else "") + (f" {account[0]}" if account else "")
        reply = await respond_to_forecast(forecast_prompt, request, session, failure,
                                          source_ids=result.matching_document_ids)
    audit("agent.compound.completed", intent=action.action)
    return {**reply, "text": search_text + "\n\n" + reply["text"]}


async def respond_to_compound(prompt, request, session, failure):
    if session is None:
        return None
    parts = SECOND_ACTION.split(prompt, maxsplit=1)
    if len(parts) == 2:
        first, second = parts
        if history.SEARCH_ACTION.match(first.strip().casefold()) and history.HISTORY_SUBJECT.search(first.casefold()):
            previous = history.searches.get(session, history.Search())
            found = await history.respond_to_search(first, request, session, failure)
            if found is None:
                return None
            action = FollowUp("repeat" if second.casefold().startswith("повтор") else "forecast", second)
            if history.searches.get(session, history.Search()) == previous and not found.startswith(("Платёж", "Найдено")):
                return {"text": found}
            return await continue_with(action, found, request, session, failure)
        if re.search(r"\b(?:баланс|остаток)\b", first, re.I) and second.casefold().startswith("подготов"):
            account = re.search(r"\bна\s+сч[её]те\s+\d{1,2}\b", first, re.I)
            balance_prompt = "Покажи баланс" + (f" {account[0]}" if account else "")
            balance = await respond_to_forecast(balance_prompt, request, session, failure)
            second += f" со счёта {account[0].split()[-1]}" if account and "сч" not in second.casefold() else ""
            intake = await respond_to_new_payment(second, request, session)
            return {**intake, "text": balance["text"] + "\n\n" + intake["text"]}
    action = follow_ups.get(session)
    if action:
        if re.fullmatch(r"\s*(?:нет|отмена|отмени(?:те)?|не отправляй(?:те)?)[.!]?\s*", prompt.casefold()):
            follow_ups.pop(session, None)
            history.searches.pop(session, None)
            remember_reason(session, "Составной сценарий отменён на шаге уточнения.")
            return {"text": "Подготовка платежа отменена.", "clearPaymentPreview": True}
        if history.SEARCH_ACTION.search(prompt.casefold()):
            follow_ups.pop(session, None)
            return None
        found = await history.respond_to_search(prompt, request, session, failure)
        if found:
            return await continue_with(action, found, request, session, failure)
    return None
