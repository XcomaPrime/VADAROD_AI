import json
import os
import re
from calendar import monthrange
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import date, datetime
from http import HTTPStatus
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator

from app.bank_context import remember_reason
from app.bank_directory import CLIENT_ID, PROFILE_PATH, bank_error, find_counterparties, logger


router = APIRouter()
fixture = json.loads(Path(__file__).with_name("fixtures").joinpath("demo_history.json").read_text(encoding="utf-8"))
DOCUMENTS_PATH = PROFILE_PATH + "/documents"
SOURCE = "локальный API истории платежей"
SEARCH_ACTION = re.compile(r"\b(?:найд\w*|найти|ищ\w*|отыщ\w*|покаж\w*|показать)\b")
HISTORY_SUBJECT = re.compile(r"\b(?:плат[её]ж\w*|операци\w*|транзакци\w*|перевод\w*|истори\w*)\b")
COUNTERPARTY_HINT = re.compile(r"\b(?:контрагент\w*|поставщик\w*|получател\w*)\b")
DATE_TOKEN = re.compile(r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?!\d)")
MONTHS = ("январ", "феврал", "март", "апрел", "ма", "июн", "июл", "август", "сентябр", "октябр", "ноябр", "декабр")
MONTH_TOKEN = re.compile(rf"\b({'|'.join(MONTHS)})[а-яё]*\s+(\d{{4}})\b")
GENERAL_SEARCH_WORD = re.compile(
    r"(?:найд\w*|найти|ищ\w*|отыщ\w*|покаж\w*|показать|последн\w*|исполненн\w*|"
    r"прошл\w*|банковск\w*|плат[её]ж\w*|операци\w*|транзакци\w*|перевод\w*|истори\w*|"
    r"пожалуйста|все|всю|мой|мои|мою|мне|за|с|по|до|в|на|от|года|г)"
)
COUNTERPARTY_REPLY = re.compile(r"(?:[а-яёa-z][а-яёa-z\-]+(?:\s+[а-яёa-z][а-яёa-z\-]+){0,2}|cp-\d{3}|\d{9})[.!]?")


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
    return datetime.strptime(attributes(document)["COMMON_COLUMNS_DOC_DATE"], "%d.%m.%Y").date()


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
        UUID(request.headers.get("X-Request-ID", ""))
        parsed_client_id = int(client_id)
        filters = DocumentFilters.model_validate(dict(request.query_params))
    except ValueError:
        return bank_error(request, HTTPStatus.BAD_REQUEST, "Invalid client, request ID or document filters")
    if filters.dateFrom and filters.dateTo and filters.dateFrom > filters.dateTo:
        return bank_error(request, HTTPStatus.BAD_REQUEST, "dateFrom must be on or before dateTo")
    if parsed_client_id != CLIENT_ID:
        return bank_error(request, HTTPStatus.NOT_FOUND, "Client not found")
    if os.getenv("BANK_ENABLE_DEMO_FAILURE") == "1" and request.headers.get("X-Demo-Failure") == "history":
        return bank_error(request, HTTPStatus.INTERNAL_SERVER_ERROR, "Simulated history service failure")

    matching = [
        document for document in fixture["documents"]
        if (filters.docType is None or document["docType"] == filters.docType)
        and (filters.statusId is None or document["status"]["id"] == filters.statusId)
        and (filters.isFavorite is None or document["isFavorite"] == filters.isFavorite)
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


searches: OrderedDict[UUID, Search] = OrderedDict()


def remember(session_id: UUID | None, search: Search):
    if session_id is None:
        return
    searches[session_id] = search
    searches.move_to_end(session_id)
    if len(searches) > 128:
        searches.popitem(last=False)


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
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=request.app), base_url="http://bank-mock") as client:
        while True:
            request_id = str(uuid4())
            headers = {"X-Request-ID": request_id}
            if simulate_failure:
                headers["X-Demo-Failure"] = "history"
            response = await client.get(
                DOCUMENTS_PATH, params={"docType": "PAYDOCBY", "statusId": 17041, "limit": page_size,
                                        "offset": len(documents)},
                headers=headers,
            )
            page = response.json() if response.is_success else []
            logger.info(json.dumps({"event": "bank.documents.read", "requestId": request_id,
                                    "endpoint": DOCUMENTS_PATH, "status": response.status_code,
                                    "resultCount": len(page)}))
            response.raise_for_status()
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
    new_search = from_tool or (SEARCH_ACTION.search(text) and HISTORY_SUBJECT.search(text))
    name_reply = (previous.awaiting_counterparty and COUNTERPARTY_REPLY.fullmatch(text.strip())
                  and not re.match(r"(?:переведи|перечисли|оплати|заплати|скинь|привет|спасибо|да|нет)\b", text.strip()))
    try:
        unps = await find_counterparties(request, text) if new_search or previous.awaiting_counterparty else ()
    except httpx.HTTPError:
        return finish("Справочник контрагентов сейчас недоступен. Повторите поиск позже.",
                      "Я не смог сверить контрагента через API справочника. Поиск не выполнялся.")
    selection = re.fullmatch(r"(?:документ\s+)?[№#]?\s*(\d{8})(?:[.!])?", text.strip())
    chosen_id = int(selection[1]) if selection and previous.document_ids else None
    follow_up = chosen_id is not None or (previous.awaiting_counterparty and bool(unps or name_reply))
    if not new_search and not follow_up:
        return None

    if new_search:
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
        search = Search(unps=unps, start=start, end=end, latest="последн" in text)
        if not unps and (COUNTERPARTY_HINT.search(text) or not general_history_search(text)):
            remember(session_id, replace(search, awaiting_counterparty=True))
            return finish("Уточните контрагента. Укажите точное название, УНП или код из справочника.",
                          "Не удалось однозначно определить контрагента. Поиск по другим получателям не выполнялся.")
    elif chosen_id is not None:
        if chosen_id not in previous.document_ids:
            return finish("Укажите номер одного из предложенных документов.",
                          "Этот номер не относится к предложенным результатам в текущей сессии.")
        search = previous
    else:
        if not unps:
            return finish("Уточните контрагента. Укажите точное название, УНП или код из справочника.",
                          "Введённое название не совпало со справочником. Условия поиска сохранены.")
        search = replace(previous, unps=unps, awaiting_counterparty=False)

    try:
        documents = await fetch_history(request, simulate_failure)
    except httpx.HTTPError as error:
        status = f"HTTP {error.response.status_code}" if isinstance(error, httpx.HTTPStatusError) else "ошибку соединения"
        return finish("История платежей сейчас недоступна. Повторите поиск позже.",
                      f"API истории вернул {status}. Я не смог получить документы и не могу сделать вывод о платеже.")

    matches = []
    for document in documents:
        if chosen_id is not None and document["id"] != chosen_id:
            continue
        if search.unps and attributes(document).get("COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER") not in search.unps:
            continue
        day = execution_time(document).date()
        if (search.start and day < search.start) or (search.end and day > search.end):
            continue
        matches.append(document)

    if not matches:
        remember(session_id, replace(search, document_ids=()))
        return finish("Исполненные платежи не найдены. Уточните контрагента или измените период.",
                      "API истории ответил успешно, но ни один исполненный документ не подошёл по фильтрам запроса.")
    matches.sort(key=lambda document: (execution_time(document), document["id"]), reverse=True)
    if search.latest or len(matches) == 1:
        remember(session_id, replace(search, document_ids=(), selected_document_id=matches[0]["id"]))
        rule = "выбрал наиболее позднюю по времени исполнения" if search.latest else "выбрал по заданным параметрам"
        return finish(format_payment(matches[0]), f"Запросил исполненные документы демо-клиента и {rule} запись.\n"
                      + format_payment(matches[0]))

    choices = matches[:5]
    remember(session_id, replace(search, document_ids=tuple(document["id"] for document in choices)))
    heading = f"Найдено платежей: {len(matches)}. Укажите номер нужного документа."
    return finish("\n\n".join([heading, *(format_payment(document) for document in choices)]),
                  f"По условиям подошло несколько документов ({len(matches)}). Запросил номер, чтобы выбрать конкретную операцию.")
