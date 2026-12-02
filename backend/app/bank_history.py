import json
import os
import re
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime
from difflib import get_close_matches
from http import HTTPStatus
from uuid import UUID

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator
from app.agent.transfer_intake import is_recipient_reply

from app.bank_context import SessionValues, audit, remember_reason
from app.bank_directory import (
    CLIENT_ID, PROFILE_PATH, bank_error, bank_failure, bank_read, bank_recovery, check_request, documents,
    explicit_parties, fetch_counterparties, matched_counterparties,
)


router = APIRouter()
fixture = {"clientId": CLIENT_ID, "documents": [document.model_dump() for document in documents]}
DOCUMENTS_PATH = PROFILE_PATH + "/documents"
SOURCE = "локальный API истории платежей"
SEARCH_ACTION = re.compile(r"\b(?:найд\w*|наиди|найдти|найти|ищ\w*|отыщ\w*|покаж\w*|показать)\b")
HISTORY_SUBJECT = re.compile(r"\b(?:плат[её]ж\w*|операци\w*|транзакци\w*|перевод\w*|истори\w*)\b")
COUNTERPARTY_HINT = re.compile(r"\b(?:контрагент\w*|поставщик\w*|получател\w*)\b")
DATE_TOKEN = re.compile(r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?!\d)")
MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр")
MONTH_TOKEN = re.compile(rf"\b({'|'.join(MONTHS)})[а-яё]*\s+(\d{{4}})\b")
GENERAL_SEARCH_WORD = re.compile(
    r"(?:найд\w*|найти|ищ\w*|отыщ\w*|покаж\w*|показать|последн\w*|исполненн\w*|"
    r"прошл\w*|банковск\w*|плат[её]ж\w*|операци\w*|транзакци\w*|перевод\w*|истори\w*|"
    r"пожалуйста|все|всю|весь|мой|мои|мою|мне|за|с|по|до|в|на|от|год|года|г)"
)


class DocumentFilters(BaseModel):
    docType: str | None = None
    statusId: int | None = None
    dateFrom: date | None = None
    dateTo: date | None = None
    isFavorite: bool | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)

    @field_validator("dateFrom", "dateTo", mode="before")
    @classmethod
    def validate_date(cls, value):
        if value is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError("Expected YYYY-MM-DD")
        return value


def attributes(document):
    return {field["enumName"]: field["value"] for field in document["attributes"]}


def document_date(document):
    raw = attributes(document).get("COMMON_COLUMNS_DOC_DATE")
    return datetime.strptime(raw, "%d.%m.%Y").date() if raw else date.min


def execution_time(document):
    value = attributes(document).get("COMMON_COLUMNS_DATE_EXECUTION")
    if value and len(value) > 10:
        return datetime.strptime(value, "%d.%m.%Y %H:%M:%S")
    if value:
        return datetime.strptime(value, "%d.%m.%Y")
    return datetime.combine(document_date(document), datetime.min.time())


@router.get("/api/v1/clients/{client_id}/documents")
async def list_documents(client_id: str, request: Request):
    try:
        filters = DocumentFilters.model_validate(dict(request.query_params))
    except ValueError:
        return bank_error(request, HTTPStatus.BAD_REQUEST, "Invalid client, request ID or document filters")
    if filters.dateFrom and filters.dateTo and filters.dateFrom > filters.dateTo:
        return bank_error(request, HTTPStatus.BAD_REQUEST, "dateFrom must be on or before dateTo")
    if error := check_request(client_id, request):
        return error
    if os.getenv("BANK_ENABLE_DEMO_FAILURE") == "1" and request.headers.get("X-Demo-Failure") == "history":
        return bank_error(request, HTTPStatus.INTERNAL_SERVER_ERROR, "Simulated history service failure")

    source_documents = list(fixture["documents"])
    if filters.statusId != 17041:
        from app.bank_payment import document_response
        from app.payment_store import list_mock_documents

        source_documents.extend(document_response(
            row["id"], json.loads(row["attributes"]), row["status"], bool(row["is_favorite"]), row["service_type"],
        ) for row in list_mock_documents())
    matching = [
        document for document in source_documents
        if (filters.docType is None or document["docType"] == filters.docType)
        and (filters.statusId is None or document["status"]["id"] == filters.statusId)
        and (filters.isFavorite is None or document["isFavorite"] == filters.isFavorite)
        and (not (filters.dateFrom or filters.dateTo) or document_date(document) != date.min)
        and (filters.dateFrom is None or document_date(document) >= filters.dateFrom)
        and (filters.dateTo is None or document_date(document) <= filters.dateTo)
    ]
    matching.sort(key=lambda document: (document_date(document), document["id"]), reverse=True)
    return matching[filters.offset:filters.offset + filters.limit]


@dataclass(frozen=True)
class Search:
    unps: tuple[str, ...] = ()
    start: date | None = None
    end: date | None = None
    latest: bool = False
    document_ids: tuple[int, ...] = ()
    awaiting_counterparty: bool = False
    selected_document_id: int | None = None
    matching_document_ids: tuple[int, ...] = ()
    purpose: str | None = None


def purpose_filter(text):
    match = re.search(r"\b(?:за|с назначением)\s+[«\"]?([а-яёa-z][а-яёa-z-]+)", text)
    if not match or MONTH_TOKEN.search(text) or any(match[1].startswith(month) for month in MONTHS):
        return None
    if match[1] in {"период", "прошлый", "текущий", "сегодня", "вчера"}:
        return None
    return match[1][:-1] if len(match[1]) > 4 and match[1][-1] in "аяеуюы" else match[1]


searches = SessionValues("payment_search", Search)


def remember(session_id: UUID | None, search: Search):
    searches[session_id] = search


def parse_period(text: str):
    tokens = list(DATE_TOKEN.finditer(text))
    if tokens:
        dates = [date.fromisoformat(token[0]) if "-" in token[0] else datetime.strptime(token[0], "%d.%m.%Y").date()
                 for token in tokens]
        if len(dates) == 1:
            prefix = text[:tokens[0].start()]
            if re.search(r"\bс\s+$", prefix):
                return dates[0], None
            if re.search(r"\b(?:по|до)\s+$", prefix):
                return None, dates[0]
            return dates[0], dates[0]
        if len(dates) != 2 or dates[0] > dates[1]:
            raise ValueError("Invalid date range")
        return dates[0], dates[1]
    month_match = MONTH_TOKEN.search(text)
    if month_match:
        month = MONTHS.index(month_match[1]) + 1
        year = int(month_match[2])
        return date(year, month, 1), date(year, month, monthrange(year, month)[1])
    return None, None


def general_history_search(text: str):
    remainder = MONTH_TOKEN.sub(" ", DATE_TOKEN.sub(" ", text))
    words = re.findall(r"\w+", remainder)
    return bool(words) and all(GENERAL_SEARCH_WORD.fullmatch(word) for word in words)


async def fetch_history(request: Request, simulate_failure: bool):
    documents = []
    page_size = 20
    while True:
        page = await bank_read(
            request, DOCUMENTS_PATH, "bank.documents.read", "/api/v1/clients/{id}/documents",
            failure="history" if simulate_failure else None,
            filters={"docType": "PAYDOCBY", "statusId": 17041, "limit": page_size, "offset": len(documents)},
        )
        documents.extend(page)
        if len(page) < page_size:
            return documents


def format_payment(document):
    fields = attributes(document)
    timestamp = execution_time(document)
    label = "Дата исполнения" if fields.get("COMMON_COLUMNS_DATE_EXECUTION") else "Дата документа"
    amount = fields["COMMON_COLUMNS_AMOUNT"].replace(".", ",")
    return (
        f"Платёж №{document['id']}\n"
        f"{label}: {timestamp:%d.%m.%Y}\n"
        f"Получатель: {fields['COMMON_COLUMNS_CONTRAGENT']}\n"
        f"Сумма: {amount} BYN\n"
        f"Назначение: {fields['PAYMENT_PURPOSE']}\n"
        f"Источник: {SOURCE}."
    )


async def respond_to_search(prompt: str, request: Request, session_id: UUID | None, simulate_failure: bool, *, from_tool=False):
    def finish(reply, reason):
        remember_reason(session_id, reason)
        return reply

    text = prompt.casefold()
    previous = searches.get(session_id, Search())
    new_search = from_tool or (
        SEARCH_ACTION.match(text.strip()) and HISTORY_SUBJECT.search(text)
        and not re.match(r"\w+[,\s]+\s*(?:как|где|куда|зачем)\b", text.strip())
    )
    name_reply = (previous.awaiting_counterparty
                  and (is_recipient_reply(prompt.strip()) or text.strip(" .!?") == "только найденные"))
    try:
        parties = await fetch_counterparties(request) if new_search or name_reply else []
        unps = matched_counterparties(parties, text)
    except httpx.HTTPError:
        return finish("Справочник контрагентов сейчас недоступен. Повторите поиск позже.",
                      "Я не смог сверить контрагента через API справочника. Поиск не выполнялся.")
    selection = re.fullmatch(r"(?:документ\s+)?[№#]?\s*(\d{8})(?:[.!])?", text.strip())
    chosen_id = int(selection[1]) if selection and previous.document_ids else None
    follow_up = chosen_id is not None or (previous.awaiting_counterparty and bool(unps or name_reply))
    if not new_search and not follow_up:
        return None

    if new_search:
        if not unps and re.search(r"\b(?:этому|этому же|тому же)\s+(?:контрагенту|получателю|поставщику)\b", text):
            unps = previous.unps
        try:
            start, end = parse_period(text)
        except ValueError:
            return finish("Проверьте даты. Укажите день в формате ДД.ММ.ГГГГ или диапазон от ранней даты к поздней.",
                          "Даты не образуют допустимый период. API истории не вызывался.")
        if start is None and end is None and re.search(
            r"\b(?:за|с|по|до)\s+(?:период|прошл\w+|текущ\w+|\d{1,2}[./]|"
            rf"(?:{'|'.join(MONTHS)})[а-яё]*)", text,
        ):
            return finish("Укажите точные даты поиска, например с 01.11.2026 по 30.11.2026.",
                          "Я запросил период, чтобы не выбирать произвольные границы поиска.")
        purpose = purpose_filter(text)
        search = Search(unps=unps, start=start, end=end, latest="последн" in text, purpose=purpose)
        names = explicit_parties(prompt)
        unresolved = [name for name in names if not matched_counterparties(parties, name)]
        if unresolved and unps:
            remember(session_id, replace(search, awaiting_counterparty=True))
            audit("bank.search.clarification", errorCode="COUNTERPARTY_NOT_FOUND")
            return finish(f"Не найден контрагент: {', '.join(unresolved)}. Уточните название или УНП либо напишите «Только найденные».",
                          "Часть получателей нашлась в справочнике. Для остальных нужно уточнение перед выполнением поиска.")
        if not unps and not purpose and (COUNTERPARTY_HINT.search(text) or not general_history_search(text)):
            remember(session_id, replace(search, awaiting_counterparty=True))
            near = (get_close_matches(names[0].casefold(), [party["name"].casefold() for party in parties], n=1, cutoff=0.8)
                    if len(names) == 1 else [])
            candidate = next((party["name"] for party in parties if near and party["name"].casefold() == near[0]), None)
            issue = (f" Не найдены: {', '.join(unresolved)}." if len(unresolved) > 1
                     else f" Возможно, вы имели в виду «{candidate}»?" if candidate else "")
            return finish("Уточните контрагента. Укажите точное название, УНП или код из справочника." + issue,
                          "Не удалось однозначно определить контрагента. Поиск по другим получателям не выполнялся.")
    elif chosen_id is not None:
        if chosen_id not in previous.document_ids:
            return finish("Укажите номер одного из предложенных документов.",
                          "Этот номер не относится к предложенным результатам в текущей сессии.")
        search = previous
    else:
        only_found = text.strip(" .!?") == "только найденные" and previous.unps
        if not unps and not only_found:
            return finish("Уточните контрагента. Укажите точное название, УНП или код из справочника.",
                          "Введённое название не совпало со справочником. Условия поиска сохранены.")
        search = replace(previous, unps=tuple(dict.fromkeys((*previous.unps, *unps))), awaiting_counterparty=False)

    try:
        documents = await fetch_history(request, simulate_failure)
    except httpx.HTTPError as error:
        code, status = bank_failure(error)
        advice = (bank_recovery(code) if code and code < 500
                  else "Повторите поиск позже или запросите текущий баланс.")
        return finish(f"История платежей сейчас недоступна. {advice}",
                      f"API истории вернул {status}. Я не смог получить документы и не могу сделать вывод о платеже.")

    matches = []
    for document in documents:
        if chosen_id is not None and document["id"] != chosen_id:
            continue
        if search.unps and attributes(document).get("COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER") not in search.unps:
            continue
        if search.purpose and search.purpose not in attributes(document)["PAYMENT_PURPOSE"].casefold():
            continue
        day = execution_time(document).date()
        if (search.start and day < search.start) or (search.end and day > search.end):
            continue
        matches.append(document)

    if not matches:
        audit("bank.search.result", resultCount=0)
        remember(session_id, replace(search, document_ids=(), matching_document_ids=(), selected_document_id=None))
        next_step = "Измените период поиска." if (search.start or search.end) and not search.unps else (
            "Уточните контрагента или измените период."
        )
        return finish(f"Исполненные платежи не найдены. {next_step}",
                      "API истории ответил успешно, но ни один исполненный документ не подошёл по фильтрам запроса.")
    matches.sort(key=lambda document: (execution_time(document), document["id"]), reverse=True)
    if search.latest or len(matches) == 1:
        audit("bank.search.result", resultCount=len(matches), documentId=matches[0]["id"])
        remember(session_id, replace(search, document_ids=(), selected_document_id=matches[0]["id"],
                                     matching_document_ids=(matches[0]["id"],)))
        rule = "выбрал наиболее позднюю по времени исполнения" if search.latest else "выбрал по заданным параметрам"
        result = format_payment(matches[0])
        amount = attributes(matches[0])["COMMON_COLUMNS_AMOUNT"].replace(".", ",")
        remember_reason(
            session_id, f"Запросил исполненные документы демо-клиента и {rule} запись.\n{result}",
            topic="payment",
            amount_source=f"Сумма {amount} BYN получена из документа №{matches[0]['id']} через {SOURCE}.",
        )
        return result

    choices = matches[:5]
    audit("bank.search.result", resultCount=len(matches))
    remember(session_id, replace(search, document_ids=tuple(document["id"] for document in choices),
                                 matching_document_ids=tuple(document["id"] for document in matches)))
    heading = f"Найдено платежей: {len(matches)}. Укажите номер нужного документа."
    return finish("\n\n".join([heading, *(format_payment(document) for document in choices)]),
                  f"По условиям подошло несколько документов ({len(matches)}). Запросил номер, чтобы выбрать конкретную операцию.")
