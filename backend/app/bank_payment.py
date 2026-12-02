import json
import os
import re
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from app import bank_history as history
from app import payment_store as store
from app.bank_context import remember_reason
from app.bank_directory import ACCOUNTS, fetch_balance, fetch_profile, find_counterparties, payment_settings as account


router = APIRouter()
mock = FastAPI()
MINSK = ZoneInfo("Europe/Minsk")
READY = 17010
ACCEPTED = 17020
AMOUNT = "COMMON_COLUMNS_AMOUNT"
PURPOSE = "PAYMENT_PURPOSE"
PAYER = "COMMON_COLUMNS_CUSTOMER_ACCOUNT"
PAYEE = "COMMON_COLUMNS_CONTRAGENT_ACCOUNT"
RECIPIENT = "COMMON_COLUMNS_CONTRAGENT"
PAYMENT_FIELDS = (
    "PAYMENT_TYPE", "PAYMENT_URGENCY", "CHARGES_TYPE", "COMMON_COLUMNS_CUSTOMER_UNP",
    RECIPIENT, "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER", PAYEE, "CONTRAGENT_BANK_NAME",
    "COMMON_COLUMNS_CONTRAGENT_BANK_BIC", "COMMON_COLUMNS_CONTRAGENT_BANK_COUNTRY_CODE", PURPOSE, AMOUNT,
)


@dataclass(frozen=True)
class AccountSelection:
    source_id: int
    fields: dict
    accounts: tuple[str, ...]


account_selections: OrderedDict[UUID, AccountSelection] = OrderedDict()


class CreateDocument(BaseModel):
    docType: Literal["PAYDOCBY"]
    serviceType: Literal["INTERNET_CLIENT"]
    customerCreatorId: int


class Attribute(BaseModel):
    enumName: str
    value: str


class FillDocument(BaseModel):
    attributes: list[Attribute]


class SignDocument(BaseModel):
    signerId: int
    signType: Literal["OTP_SMS"]
    signature: Literal["000000"]


class Decision(BaseModel):
    sessionId: UUID
    accept: StrictBool


def mock_context(request: Request, client_id: int, action: str):
    if client_id != history.CLIENT_ID:
        raise HTTPException(404, "Client not found")
    try:
        request_id = UUID(request.headers.get("X-Request-ID", ""))
        preview_id = UUID(request.headers.get("X-Preview-ID", ""))
    except ValueError as error:
        raise HTTPException(400, "Missing or invalid mock request context") from error
    if action in ("create", "sign") and request.headers.get("X-Idempotency-Key") != str(uuid5(preview_id, action)):
        raise HTTPException(409, "Unexpected idempotency key for this operation")
    return str(preview_id), str(request_id)


@mock.exception_handler(store.PaymentConflict)
async def mock_conflict(request: Request, error: store.PaymentConflict):
    return JSONResponse({"detail": str(error)}, status_code=409)


@mock.post("/api/v1/clients/{client_id}/documents")
async def create_document(client_id: int, payload: CreateDocument, request: Request):
    preview_id, request_id = mock_context(request, client_id, "create")
    if payload.customerCreatorId != account["customerCreatorId"]:
        raise HTTPException(403, "Invalid mock creator")
    with store.transaction() as db:
        store.approved_attributes(db, preview_id)
        current = store.mock_document(db, preview_id)
        if current is None:
            document_id = db.execute(
                "INSERT INTO mock_payment_documents (preview_id) VALUES (?)", (preview_id,)
            ).lastrowid
            store.log_event(db, "bank.documents.created", preview_id, document_id)
        else:
            document_id = current["id"]
    return JSONResponse({"id": document_id}, status_code=201,
                        headers={"Location": f"{history.DOCUMENTS_PATH}/{document_id}", "X-Request-ID": request_id})


def valid_iban(value: str):
    if not re.fullmatch(r"BY\d{2}[A-Z0-9]{24}", value):
        return False
    rearranged = value[4:] + value[:4]
    return int("".join(char if char.isdigit() else str(ord(char) - 55) for char in rearranged)) % 97 == 1


def valid_amount(value: str, available: str | None = None):
    return bool(re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", value)
                and 0 < Decimal(value) and (available is None or Decimal(value) <= Decimal(available)))


def document_response(document_id: int, fields: dict, status: int):
    return {
        "id": document_id, "docType": "PAYDOCBY", "isFavorite": False,
        "serviceType": account["serviceType"], "customerCreatorId": account["customerCreatorId"],
        "attributes": [{"enumName": key, "value": value} for key, value in fields.items()],
        "status": {"id": status, "name": "Принят в симуляции" if status == ACCEPTED else "Готов к подписанию"},
    }


@mock.patch("/api/v1/clients/{client_id}/documents/{document_id}")
async def fill_document(client_id: int, document_id: int, payload: FillDocument, request: Request):
    preview_id, _ = mock_context(request, client_id, "fill")
    fields = {item.enumName: item.value for item in payload.attributes}
    if len(fields) != len(payload.attributes):
        raise HTTPException(400, "Duplicate attributes")
    with store.transaction() as db:
        expected = store.approved_attributes(db, preview_id)
        current = store.mock_document(db, preview_id, document_id)
        if fields != expected:
            raise HTTPException(409, "Submitted attributes differ from the approved preview")
        payer = ACCOUNTS.get(fields[PAYER])
        if not (payer and valid_iban(fields[PAYER]) and fields["COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE"] == payer["currencyCode"]
                and valid_iban(fields[PAYEE]) and valid_amount(fields[AMOUNT], payer["balance"])):
            raise HTTPException(422, "Invalid payment details")
        if current["status"] != 0:
            return document_response(document_id, json.loads(current["attributes"]), current["status"])
        fields["COMMON_COLUMNS_DOC_NUMBER"] = str(document_id)
        db.execute("UPDATE mock_payment_documents SET status = ?, attributes = ? WHERE id = ?",
                   (READY, json.dumps(fields, ensure_ascii=False), document_id))
        store.log_event(db, "bank.documents.filled", preview_id, document_id)
    return document_response(document_id, fields, READY)


@mock.post("/api/v1/clients/{client_id}/documents/{document_id}/sign")
async def sign_document(client_id: int, document_id: int, payload: SignDocument, request: Request):
    preview_id, _ = mock_context(request, client_id, "sign")
    if payload.signerId != account["customerCreatorId"]:
        raise HTTPException(403, "Invalid mock signer")
    with store.transaction() as db:
        store.approved_attributes(db, preview_id)
        current = store.mock_document(db, preview_id, document_id)
        fields = json.loads(current["attributes"])
        if current["status"] == ACCEPTED:
            return document_response(document_id, fields, ACCEPTED)
        if current["status"] != READY:
            raise HTTPException(409, "Document not ready to sign")
        if os.getenv("BANK_ENABLE_DEMO_FAILURE") == "1" and request.headers.get("X-Demo-Failure") == "sign":
            store.log_event(db, "bank.documents.sign_failed", preview_id, document_id)
            return JSONResponse({"detail": "Simulated signing failure"}, status_code=500)
        fields["COMMON_COLUMNS_DATE_RECEIVED"] = datetime.now(MINSK).strftime("%d.%m.%Y %H:%M:%S")
        db.execute("UPDATE mock_payment_documents SET status = ?, attributes = ? WHERE id = ?",
                   (ACCEPTED, json.dumps(fields, ensure_ascii=False), document_id))
        store.log_event(db, "bank.documents.accepted", preview_id, document_id)
    return document_response(document_id, fields, ACCEPTED)


async def submit_payment(preview_id: UUID, fields: dict, simulate_failure: bool):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url="http://bank-mock") as client:
        async def call(action, method, path, payload):
            request_id = str(uuid4())
            headers = {"X-Request-ID": request_id, "X-Preview-ID": str(preview_id),
                       "X-Idempotency-Key": str(uuid5(preview_id, action))}
            if simulate_failure:
                headers["X-Demo-Failure"] = "sign"
            response = await client.request(method, path, json=payload, headers=headers)
            history.logger.info(json.dumps({"event": f"bank.documents.{action}", "requestId": request_id,
                                            "previewId": str(preview_id), "status": response.status_code}))
            return response.raise_for_status().json()

        document = await call("create", "POST", history.DOCUMENTS_PATH, {
            "docType": "PAYDOCBY", "serviceType": account["serviceType"], "customerCreatorId": account["customerCreatorId"],
        })
        path = f"{history.DOCUMENTS_PATH}/{document['id']}"
        await call("fill", "PATCH", path, {"attributes": [
            {"enumName": key, "value": value} for key, value in fields.items()
        ]})
        return await call("sign", "POST", f"{path}/sign", {
            "signerId": account["customerCreatorId"], "signType": "OTP_SMS", "signature": "000000",
        })


@router.post("/api/chat/payment/{preview_id}/decision")
async def payment_decision(preview_id: UUID, decision: Decision, demoFailure: bool = False):
    try:
        preview = store.decide(str(decision.sessionId), str(preview_id), decision.accept)
    except store.PaymentConflict as error:
        remember_reason(decision.sessionId, "Сервер отклонил действие с этой версией превью. Банковская запись по этому запросу не началась.")
        return JSONResponse({"text": str(error)}, status_code=409)
    if not decision.accept:
        if preview["state"] == "approved":
            return JSONResponse({"text": "Это превью уже подтверждено. Повторите отправку, чтобы получить статус.",
                                 "outcome": "retry"}, status_code=409)
        remember_reason(decision.sessionId, "В журнале записан отказ по этому превью. Создание и отправка документа не запускались.")
        return {"text": "Отказ записан. Платёж не отправлен.", "outcome": "declined"}
    try:
        document = await submit_payment(preview_id, json.loads(preview["attributes"]), demoFailure)
    except httpx.HTTPError as error:
        status = f"ответил HTTP {error.response.status_code}" if isinstance(error, httpx.HTTPStatusError) else "не вернул ответ"
        remember_reason(decision.sessionId, f"Подтверждение записано, но симулятор {status}. Приём платежа не подтверждён.")
        return JSONResponse({"text": "Симулятор не подтвердил приём. Повторите отправку из этого же превью.",
                             "outcome": "retry"}, status_code=502)
    steps = {
        "payment.approved": "записал ваше подтверждение",
        "bank.documents.created": "создал документ",
        "bank.documents.filled": "заполнил его реквизитами из подтверждённого превью",
        "bank.documents.accepted": "получил статус «Принят в симуляции»",
    }
    actions = [steps[event] for event in store.recorded_events(str(preview_id)) if event in steps]
    remember_reason(decision.sessionId, f"Источник повтора — документ №{preview['source_id']}. "
                    f"Для документа №{document['id']} журнал фиксирует, что я " + ", ".join(actions) + ".")
    return {"text": f"Платёж №{document['id']} принят в симуляции.", "outcome": "accepted",
            "documentId": document["id"], "statusId": document["status"]["id"]}


def payment_problem(session_id: UUID | None, text: str, reason: str):
    remember_reason(session_id, reason)
    return {"text": text}


def preview_reply(session_id, source_id, fields, replaces=None):
    try:
        preview_id = store.save_preview(session_id, source_id, fields, replaces)
    except store.PaymentConflict as error:
        return payment_problem(UUID(session_id), str(error),
                               "Состояние платежа изменилось. По этому запросу новое превью не создано.")
    reason = (f"Взял реквизиты из исполненного документа №{source_id}. "
              "Счёт списания подставил из демо-профиля. Превью сохранено и ждёт подтверждения.")
    if replaces is not None:
        reason = (f"Обновил превью по вашей правке. Источник реквизитов — документ №{source_id}. "
                  "Предыдущая версия больше не может быть подтверждена.")
    remember_reason(UUID(session_id), reason)
    text = (
        f"Превью повтора платежа №{source_id}\n"
        f"Сумма: {fields[AMOUNT].replace('.', ',')} BYN\n"
        f"Получатель: {fields[RECIPIENT]}\n"
        f"УНП получателя: {fields['COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER']}\n"
        f"Счёт получателя: {fields[PAYEE]}\n"
        f"БИК: {fields['COMMON_COLUMNS_CONTRAGENT_BANK_BIC']}\n"
        f"Счёт списания: {fields[PAYER]}\n"
        f"Назначение: {fields[PURPOSE]}\n"
        "Нажмите «Да, отправить в симуляцию» или «Нет» на этой карточке."
    )
    return {"text": text, "paymentPreview": preview_id}


async def select_account(request: Request, session_id: UUID, selection: AccountSelection, choice: int, *, profile=None):
    if not 1 <= choice <= len(selection.accounts):
        return payment_problem(session_id, f"Выберите номер счёта от 1 до {len(selection.accounts)}.",
                               f"Счёта под номером {choice} нет среди предложенных. Превью не создано.")
    payer_number = selection.accounts[choice - 1]
    try:
        if profile is None:
            profile = await fetch_profile(request)
        payer = await fetch_balance(request, False, payer_number)
    except httpx.HTTPError:
        return payment_problem(session_id, "Не удалось проверить счёт и его остаток. Повторите выбор позже.",
                               "API не дал проверить счёт и его остаток. Превью не создано.")
    if payer["clientId"] != history.CLIENT_ID or payer_number not in profile["accounts"]:
        return payment_problem(session_id, "Счёт недоступен для списания. Запросите повтор платежа заново.",
                               "Профиль клиента не подтвердил доступность выбранного счёта.")
    if not valid_amount(selection.fields[AMOUNT], payer["balance"]):
        remember_reason(session_id, "Сумма повтора превышает остаток выбранного счёта. Превью не создано.")
        return {"text": "На выбранном счёте недостаточно средств. Выберите другой счёт."}
    fields = {**selection.fields, PAYER: payer_number, "COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE": payer["currency"]["code"]}
    reply = preview_reply(str(session_id), selection.source_id, fields)
    if "paymentPreview" in reply:
        account_selections.pop(session_id, None)
    return reply


async def respond_to_payment(prompt: str, request: Request, session_id: UUID | None, simulate_failure: bool, *, from_tool=False):
    text = re.sub(r"^пожалуйста,?\s+", "", prompt.strip(), flags=re.IGNORECASE)
    command = text.casefold()
    selection = account_selections.get(session_id)
    choice = re.fullmatch(r"(?:сч[её]т\s*)?(\d{1,2})[.!]?", command)
    if selection and choice:
        return await select_account(request, session_id, selection, int(choice[1]))
    if selection and re.match(r"^сч[её]т\b", command):
        return payment_problem(session_id, f"Укажите номер счёта от 1 до {len(selection.accounts)}.",
                               "В ответе нет допустимого номера счёта. Превью не создано.")
    if selection and re.fullmatch(r"(?:отмена|отмени(?:те)?|нет)[.!]?", command):
        account_selections.pop(session_id, None)
        remember_reason(session_id, "Выбор счёта отменён. Банковская операция не запускалась.")
        return {"text": "Подготовка повтора отменена."}
    if session_id and re.fullmatch(r"(?:да|нет)[.!]?", command) and store.pending_preview(str(session_id)):
        return payment_problem(session_id, "Используйте кнопки под актуальным превью, чтобы подтвердить платёж или отказаться.",
                               "Согласие или отказ фиксируются кнопкой на карточке конкретного платежа. Текстовая реплика не меняет статус.")
    repeat = re.match(r"^(?:повтори(?:те)?|подготовь(?:те)?\s+повтор)\b", command)
    edit = re.match(r"^измени(?:те)?\s+(сумму|назначение)\b(?:\s+на\b)?\s*", command)
    if re.match(r"^измени(?:те)?\s+(?:сч[её]т|получател|реквизит|валют)", command):
        return payment_problem(session_id,
                               "В этом демо можно изменить сумму или назначение. Для других реквизитов выберите другой исторический платёж.",
                               "Для изменения счёта или получателя нужно сформировать новое превью повтора.")
    if not repeat and not edit and not from_tool:
        return None
    if session_id is None:
        return {"text": "Откройте чат, чтобы подготовить платёж с подтверждением в своей сессии."}

    if edit:
        previous = store.pending_preview(str(session_id))
        if previous is None:
            return payment_problem(session_id, "Сначала подготовьте превью платежа.",
                                   "В этой сессии нет ожидающего подтверждения превью, к которому можно применить правку.")
        fields = json.loads(previous["attributes"])
        value = text[edit.end():].strip()
        if edit[1] == "сумму":
            amount = value.casefold().removesuffix(" byn").replace(",", ".")
            if not valid_amount(amount, ACCOUNTS[fields[PAYER]]["balance"]):
                return payment_problem(session_id, "Укажите положительную сумму в BYN с точностью до копеек и в пределах остатка.",
                                       "Новая сумма не прошла проверку формата или остатка. Действующее превью не изменилось.")
            fields[AMOUNT] = f"{Decimal(amount):.2f}"
        elif value and len(value) <= 140:
            fields[PURPOSE] = value
        else:
            return payment_problem(session_id, "Укажите назначение длиной от 1 до 140 символов.",
                                   "Назначение оказалось пустым или длиннее 140 символов. Превью не изменилось.")
        return preview_reply(str(session_id), previous["source_id"], fields, previous["id"])

    explicit_id = re.search(r"(?:плат[её]ж(?:а)?|документ(?:а)?|[№#])\s*[№#]?\s*(\d{8})(?!\d)", command)
    explicit_choice = re.search(r"\bсо?\s+сч[её]та\s+(\d{1,2})\b", command)
    source_command = command[:explicit_choice.start()].strip() if explicit_choice else command
    previous = history.searches.get(session_id, history.Search())
    try:
        unps = await find_counterparties(request, command)
    except httpx.HTTPError:
        remember_reason(session_id, "Справочник контрагентов не ответил. Подготовка повтора остановлена.")
        return {"text": "Справочник контрагентов сейчас недоступен. Повторите запрос позже."}
    source_id = int(explicit_id[1]) if explicit_id else None
    if re.fullmatch(r"(?:повтори(?:те)?|подготовь(?:те)?\s+повтор)"
                    r"(?:\s+(?:(?:этот|найденный|последний)\s+)?плат[её]ж(?:а)?)?[.!]?", source_command):
        source_id = previous.selected_document_id
    if from_tool and source_id is None and not unps and re.search(
        r"\b(?:этот плат[её]ж|его|такой же (?:плат[её]ж|перевод)|ещ[её] раз)[.!?\s]*$", source_command
    ):
        source_id = previous.selected_document_id
    if source_id is None and not unps:
        remember_reason(session_id, "В запросе недостаточно данных о прошлой транзакции. Нужен выбранный документ или точный контрагент.")
        return {"text": "Сначала найдите и выберите платёж либо укажите номер исторического документа."}
    try:
        start, end = history.parse_period(command)
        documents = await history.fetch_history(request, simulate_failure)
    except ValueError:
        return payment_problem(session_id, "Проверьте даты и укажите период от ранней даты к поздней.",
                               "Период поиска исходного платежа не прошёл проверку. Превью не создано.")
    except httpx.HTTPError:
        remember_reason(session_id, "Во время подготовки повтора не удалось получить историю. Реквизиты и превью не сформированы.")
        return {"text": "История платежей сейчас недоступна. Повторите запрос позже."}

    matches = []
    for document in documents:
        fields = history.attributes(document)
        day = history.execution_time(document).date()
        if (source_id is None or document["id"] == source_id) and (
            not unps or fields["COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER"] in unps
        ) and (start is None or day >= start) and (end is None or day <= end):
            matches.append(document)
    if not matches:
        return payment_problem(session_id, "Исполненный платёж не найден. Проверьте номер, контрагента или период.",
                               "В истории нет исполненного платежа, подходящего под заданные условия.")
    if len(matches) > 1 and "последн" not in command:
        return payment_problem(session_id, "Есть несколько платежей. Найдите нужный и укажите номер документа для повтора.",
                               "В истории подошло несколько документов. Чтобы выбрать конкретный, нужен номер платежа.")

    source = max(matches, key=lambda item: (history.execution_time(item), item["id"]))
    historical = history.attributes(source)
    fields = {key: historical.get(key) for key in PAYMENT_FIELDS}
    if re.search(r"\bна\s+(?:сумму\b|[-−]?\d)", command):
        amount = re.search(r"\bна\s+(?:сумму\s+)?(\d{1,12}(?:[.,]\d{1,2})?)"
                           r"\s*(?:byn)?(?:\s+со?\s+сч[её]та\s+\d{1,2})?[.!]?$", command)
        if amount is None or not valid_amount(amount[1].replace(",", ".")):
            return payment_problem(session_id, "Укажите положительную сумму в BYN с точностью до копеек.",
                                   "Сумма повтора не прошла проверку формата. Превью не создано.")
        fields[AMOUNT] = amount[1].replace(",", ".")
    if not (all(fields.values()) and valid_iban(fields[PAYEE]) and valid_amount(fields[AMOUNT])):
        return payment_problem(session_id, "В исходном платеже есть неполные или некорректные реквизиты. Выберите другой документ.",
                               "Реквизиты из истории не прошли проверку. Превью не создано.")
    fields[AMOUNT] = f"{Decimal(fields[AMOUNT]):.2f}"
    fields["COMMON_COLUMNS_DOC_DATE"] = datetime.now(MINSK).strftime("%d.%m.%Y")
    try:
        profile = await fetch_profile(request)
    except httpx.HTTPError:
        remember_reason(session_id, "Профиль клиента не получен. Я не могу проверить доступные счета.")
        return {"text": "Профиль клиента сейчас недоступен. Повторите запрос позже."}
    accounts = tuple(number for number in profile["accounts"] if number in ACCOUNTS)
    if not accounts:
        return payment_problem(session_id, "В профиле нет доступного счёта списания.",
                               "API профиля не вернул ни одного счёта, доступного для повтора платежа.")
    selection = AccountSelection(source["id"], fields, accounts)
    if explicit_choice or len(accounts) == 1:
        return await select_account(request, session_id, selection,
                                    int(explicit_choice[1]) if explicit_choice else 1, profile=profile)
    store.supersede_pending(str(session_id))
    account_selections[session_id] = selection
    account_selections.move_to_end(session_id)
    if len(account_selections) > 128:
        account_selections.popitem(last=False)
    remember_reason(session_id, "API профиля вернул несколько счетов. Нужно выбрать счёт списания, чтобы сформировать превью.")
    lines = [f"Укажите счёт списания для повтора платежа №{source['id']}:"]
    lines.extend(f"Счёт {index} •••• {number[-4:]}"
                 for index, number in enumerate(accounts, 1))
    return {"text": "\n".join(lines), "clearPaymentPreview": True}
