import asyncio
import base64
import binascii
import json
import os
import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from http import HTTPStatus
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app import bank_history as history
from app import payment_store as store
from app.agent.transfer_intake import AMOUNT as INPUT_AMOUNT, amount_from_match, valid_transfer_amount
from app.bank_context import SessionValues, audit, remember_reason, selected_recipient_source, start_turn
from app.bank_directory import (
    ACCOUNTS, bank_error, directory, fetch_balance, fetch_counterparties, fetch_profile, find_counterparties,
    matched_counterparties, mock_auth_status, mock_headers, payment_settings as account, valid_iban,
)


router = APIRouter()
mock = FastAPI()
MINSK = ZoneInfo("Europe/Minsk")
READY = 17010
ACCEPTED = 17020
AWAITING_SIGNATURE = 17015
EXECUTED = 17041
SUBMITTED_STATUSES = {AWAITING_SIGNATURE, ACCEPTED, EXECUTED}
AMOUNT = "COMMON_COLUMNS_AMOUNT"
PURPOSE = "PAYMENT_PURPOSE"
PAYER = "COMMON_COLUMNS_CUSTOMER_ACCOUNT"
PAYEE = "COMMON_COLUMNS_CONTRAGENT_ACCOUNT"
RECIPIENT = "COMMON_COLUMNS_CONTRAGENT"
RECIPIENT_UNP = "COMMON_COLUMNS_CONTRAGENT_IDENTIFICATION_NUMBER"
RECIPIENT_BIC = "COMMON_COLUMNS_CONTRAGENT_BANK_BIC"
RECIPIENT_BANK = "CONTRAGENT_BANK_NAME"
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
    origin: str | None = None


account_selections = SessionValues("payer_selection", AccountSelection)


@dataclass(frozen=True)
class RecipientSelection:
    source_id: int
    fields: dict
    directory_fields: dict
    account_choice: int | None


recipient_selections = SessionValues("recipient_selection", RecipientSelection)


@dataclass(frozen=True)
class NewPayment:
    amount: str | None = None
    unp: str | None = None
    purpose: str | None = None
    account_choice: int | None = None


new_payments = SessionValues("new_payment", NewPayment)
NEW_PAYMENT = re.compile(r"^подготовь(?:те)?\s+(?:нову\w+\s+)?(?:оплат\w*|плат[её]ж)\b", re.I)


class CreateDocument(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    docType: Literal["PAYDOCBY"]
    serviceType: Literal["INTERNET_CLIENT", "MOBILE_CLIENT"]
    customerCreatorId: int


class Attribute(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    enumName: str
    value: str | None


class FillDocument(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    attributes: list[Attribute] = Field(default_factory=list)
    isFavorite: StrictBool | None = None


class SignDocument(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    signerId: int
    signType: Literal["OTP_SMS", "GOS_ECP", "MOBILE_ECP"]
    signature: str
    certificateSerial: str | None = None
    postClientSignerId: int | None = None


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
    if status := mock_auth_status(request):
        raise HTTPException(status.value, "Invalid local mock credentials")
    if action in ("create", "sign") and request.headers.get("X-Idempotency-Key") != str(uuid5(preview_id, action)):
        raise HTTPException(409, "Unexpected idempotency key for this operation")
    return str(preview_id), str(request_id)


@mock.exception_handler(store.PaymentConflict)
async def mock_conflict(request: Request, error: store.PaymentConflict):
    return bank_error(request, HTTPStatus.CONFLICT, str(error))


@mock.exception_handler(RequestValidationError)
async def invalid_mock_request(request: Request, error: RequestValidationError):
    return bank_error(request, HTTPStatus.BAD_REQUEST, "Invalid request fields")


@mock.exception_handler(HTTPException)
async def mock_http_error(request: Request, error: HTTPException):
    return bank_error(request, HTTPStatus(error.status_code), str(error.detail))


@mock.post("/api/v1/clients/{client_id}/documents")
async def create_document(client_id: int, payload: CreateDocument, request: Request):
    preview_id, request_id = mock_context(request, client_id, "create")
    if payload.customerCreatorId != account["customerCreatorId"]:
        raise HTTPException(403, "Invalid mock creator")
    with store.transaction() as db:
        store.approved_attributes(db, preview_id)
        current = store.mock_document(db, preview_id)
        if current is None:
            if simulated_failure(request, "create"):
                raise HTTPException(500, "Simulated creation failure")
            document_id = db.execute(
                "INSERT INTO mock_payment_documents (preview_id, service_type) VALUES (?, ?)", (preview_id, payload.serviceType)
            ).lastrowid
            store.log_event(db, "bank.documents.created", preview_id, document_id)
        else:
            if current["service_type"] != payload.serviceType:
                raise HTTPException(409, "The retry must use the original document type")
            document_id = current["id"]
    return JSONResponse({"id": document_id}, status_code=201,
                        headers={"Location": f"{history.DOCUMENTS_PATH}/{document_id}", "X-Request-ID": request_id})


def valid_amount(value: str, available: str | None = None):
    return bool(re.fullmatch(r"\d{1,12}(?:\.\d{1,2})?", value)
                and 0 < Decimal(value) and (available is None or Decimal(value) <= Decimal(available)))


def document_response(document_id: int, fields: dict, status: int, favorite=False, service_type=None):
    return {
        "id": document_id, "docType": "PAYDOCBY", "isFavorite": favorite,
        "serviceType": service_type or account["serviceType"], "customerCreatorId": account["customerCreatorId"],
        "postClientCreatorId": account["postClientCreatorId"],
        "attributes": [{"enumName": key, "value": value} for key, value in fields.items()],
        "status": {"id": status, "name": {
            0: "Черновик", READY: "Готов к подписанию", AWAITING_SIGNATURE: "Ожидает вторую подпись",
            ACCEPTED: "Принят в симуляции", EXECUTED: "Исполнен",
        }[status]},
    }


@mock.patch("/api/v1/clients/{client_id}/documents/{document_id}")
async def fill_document(client_id: int, document_id: int, payload: FillDocument, request: Request):
    preview_id, _ = mock_context(request, client_id, "fill")
    updates = {item.enumName: item.value for item in payload.attributes}
    if len(updates) != len(payload.attributes):
        raise HTTPException(400, "Duplicate attributes")
    editable = set(PAYMENT_FIELDS) | {PAYER, "COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE", "COMMON_COLUMNS_DOC_DATE"}
    if updates.keys() - editable:
        raise HTTPException(400, "Unknown or system-managed attribute")
    with store.transaction() as db:
        expected = store.approved_attributes(db, preview_id)
        current = store.mock_document(db, preview_id, document_id)
        fields = json.loads(current["attributes"])
        desired = dict(fields)
        for key, value in updates.items():
            if value is None or value == "":
                desired.pop(key, None)
            elif expected.get(key) != value:
                raise HTTPException(409, "Submitted attributes differ from the approved preview")
            else:
                desired[key] = value
        favorite = bool(current["is_favorite"]) if payload.isFavorite is None else payload.isFavorite
        if current["status"] in SUBMITTED_STATUSES:
            if desired != fields or favorite != bool(current["is_favorite"]):
                raise HTTPException(409, "Document is locked")
            return document_response(document_id, fields, current["status"], favorite, current["service_type"])
        if simulated_failure(request, "fill"):
            raise HTTPException(500, "Simulated filling failure")
        fields = desired
        ready = all(fields.get(key) == value for key, value in expected.items())
        if ready:
            payer = ACCOUNTS.get(fields[PAYER])
            if not (payer and valid_iban(fields[PAYER])
                    and fields["COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE"] == str(payer["currencyCode"])
                    and valid_payment_fields(fields) and valid_amount(fields[AMOUNT], payer["balance"])):
                raise HTTPException(422, "Invalid payment details")
        fields["COMMON_COLUMNS_DOC_NUMBER"] = str(document_id)
        status = READY if ready else 0
        db.execute("UPDATE mock_payment_documents SET status = ?, attributes = ?, is_favorite = ? WHERE id = ?",
                   (status, json.dumps(fields, ensure_ascii=False), favorite, document_id))
        if ready and current["status"] != READY:
            store.log_event(db, "bank.documents.filled", preview_id, document_id)
    return document_response(document_id, fields, status, favorite, current["service_type"])


@mock.post("/api/v1/clients/{client_id}/documents/{document_id}/sign")
async def sign_document(client_id: int, document_id: int, payload: SignDocument, request: Request):
    preview_id, _ = mock_context(request, client_id, "sign")
    if (payload.signerId != account["customerCreatorId"]
            or (payload.postClientSignerId is not None and payload.postClientSignerId != account["postClientCreatorId"])):
        raise HTTPException(403, "Invalid mock signer")
    if payload.signType == "OTP_SMS":
        if payload.signature != "000000" or payload.certificateSerial is not None:
            raise HTTPException(422, "Invalid demo OTP")
    else:
        if not payload.certificateSerial or not payload.certificateSerial.strip():
            raise HTTPException(422, "A certificate serial number is required")
        try:
            if not base64.b64decode(payload.signature, validate=True):
                raise ValueError("Empty signature")
        except (binascii.Error, ValueError) as error:
            raise HTTPException(400, "The signature must be valid Base64") from error
    with store.transaction() as db:
        store.approved_attributes(db, preview_id)
        current = store.mock_document(db, preview_id, document_id)
        fields = json.loads(current["attributes"])
        if current["status"] in SUBMITTED_STATUSES:
            return document_response(document_id, fields, current["status"], bool(current["is_favorite"]), current["service_type"])
        if current["status"] != READY:
            raise HTTPException(409, "Document not ready to sign")
        if simulated_failure(request, "sign"):
            store.log_event(db, "bank.documents.sign_failed", preview_id, document_id)
            return JSONResponse({"detail": "Simulated signing failure"}, status_code=500)
        status = AWAITING_SIGNATURE if os.getenv("BANK_DEMO_SECOND_SIGNATURE") == "1" else ACCEPTED
        if status == ACCEPTED:
            fields["COMMON_COLUMNS_DATE_RECEIVED"] = datetime.now(MINSK).strftime("%d.%m.%Y %H:%M:%S")
        db.execute("UPDATE mock_payment_documents SET status = ?, attributes = ? WHERE id = ?",
                   (status, json.dumps(fields, ensure_ascii=False), document_id))
        store.log_event(db, "bank.documents.accepted" if status == ACCEPTED else "bank.documents.awaiting_signature",
                        preview_id, document_id)
    return document_response(document_id, fields, status, bool(current["is_favorite"]), current["service_type"])


def simulated_failure(request, stage):
    return os.getenv("BANK_ENABLE_DEMO_FAILURE") == "1" and request.headers.get("X-Demo-Failure") == stage


def submitted_response(preview_id):
    state = store.submitted_document(str(preview_id))
    if state and state["status"] in SUBMITTED_STATUSES:
        return document_response(state["id"], json.loads(state["attributes"]), state["status"],
                                 bool(state["is_favorite"]), state["service_type"])
    return None


async def submit_payment(preview_id: UUID, fields: dict, simulate_failure: bool):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url="http://bank-mock") as client:
        async def call(action, method, path, payload):
            started = monotonic()
            request_id = str(uuid4())
            headers = {**mock_headers(request_id), "X-Preview-ID": str(preview_id),
                       "X-Idempotency-Key": str(uuid5(preview_id, action))}
            if simulate_failure:
                headers["X-Demo-Failure"] = "sign"
            endpoint = {
                "create": "/api/v1/clients/{id}/documents",
                "fill": "/api/v1/clients/{id}/documents/{documentId}",
                "sign": "/api/v1/clients/{id}/documents/{documentId}/sign",
            }[action]
            try:
                async with asyncio.timeout(10):
                    response = await client.request(method, path, json=payload, headers=headers)
            except TimeoutError as error:
                audit(f"bank.documents.{action}", requestId=request_id, endpoint=endpoint,
                      draftVersion=str(preview_id), errorCode="TIMEOUT", durationMs=round((monotonic() - started) * 1000))
                raise httpx.ReadTimeout(f"Timeout at {action}", request=httpx.Request(method, path)) from error
            audit(f"bank.documents.{action}", requestId=request_id, endpoint=endpoint,
                  draftVersion=str(preview_id), status=response.status_code,
                  errorCode=f"HTTP_{response.status_code}" if response.is_error else None,
                  durationMs=round((monotonic() - started) * 1000))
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
    owned = store.owned_preview(str(decision.sessionId), str(preview_id))
    if owned is None or not start_turn(decision.sessionId, scenario_id=owned["scenario_id"]):
        return JSONResponse({"text": "Это превью больше недоступно для такого действия."}, status_code=409)
    try:
        preview = store.decide(str(decision.sessionId), str(preview_id), decision.accept)
    except store.PaymentConflict as error:
        audit("payment.decision.rejected", draftVersion=str(preview_id), status=409, errorCode="PREVIEW_STATE")
        remember_reason(decision.sessionId, "Сервер отклонил действие с этой версией превью. Банковская запись по этому запросу не началась.")
        return JSONResponse({"text": str(error)}, status_code=409)
    if not decision.accept:
        if preview["state"] == "approved":
            return JSONResponse({"text": "Это превью уже подтверждено. Повторите отправку, чтобы получить статус.",
                                 "outcome": "retry"}, status_code=409)
        audit("payment.decision", draftVersion=str(preview_id), confirmationDecision="declined")
        remember_reason(decision.sessionId, "В журнале записан отказ по этому превью. Создание и отправка документа не запускались.")
        return {"text": "Отказ записан. Платёж не отправлен.", "outcome": "declined"}
    audit("payment.decision", draftVersion=str(preview_id), confirmationDecision="approved")
    try:
        document = submitted_response(preview_id)
    except sqlite3.Error:
        return unknown_payment(decision.sessionId, preview_id)
    try:
        if document is None:
            document = await submit_payment(preview_id, json.loads(preview["attributes"]), demoFailure)
    except httpx.HTTPError as error:
        code = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
        problem = f"HTTP {code}" if code else "таймаут или ошибка связи"
        failed_request = getattr(error, "_request", None)
        phase = "записи"
        if failed_request:
            phase = "подписания" if failed_request.url.path.endswith("/sign") else (
                "заполнения" if failed_request.method == "PATCH" else "создания"
            )
        audit("payment.submit.error", draftVersion=str(preview_id), status=code, errorCode=problem)
        try:
            document = submitted_response(preview_id)
        except sqlite3.Error:
            return unknown_payment(decision.sessionId, preview_id)
        if document is None:
            remember_reason(decision.sessionId, f"Подтверждение записано. Ошибка на этапе {phase} ({problem}). "
                            "Проверил локальный статус: приём платежа не подтверждён.")
            if code and code < 500:
                return JSONResponse({"text": f"Симулятор отклонил запрос на этапе {phase}. "
                                             "Запись остановлена, проверьте параметры.",
                                     "outcome": "blocked"}, status_code=code)
            return JSONResponse({"text": f"Сбой на этапе {phase}. Приём не завершён. Повторите действие из этого же превью.",
                                 "outcome": "retry"}, status_code=502)
    steps = {
        "payment.approved": "записал ваше подтверждение",
        "bank.documents.created": "создал документ",
        "bank.documents.filled": "заполнил его реквизитами из подтверждённого превью",
        "bank.documents.accepted": "получил статус «Принят в симуляции»",
        "bank.documents.awaiting_signature": "получил статус «Ожидает вторую подпись»",
    }
    actions = [steps[event] for event in store.recorded_events(str(preview_id)) if event in steps]
    audit("payment.result", draftVersion=str(preview_id), documentId=document["id"], status=document["status"]["id"])
    source = (f"Источник повтора — документ №{preview['source_id']}."
              if preview["source_id"] else "Получателя проверил по справочнику.")
    match selected_recipient_source(preview["source_id"]):
        case "directory":
            source += " При расхождении вы выбрали реквизиты из справочника."
        case "history":
            source += " При расхождении вы выбрали исторические реквизиты."
    remember_reason(decision.sessionId, f"{source} "
                    f"Для документа №{document['id']} журнал фиксирует, что я " + ", ".join(actions) + ".",
                    topic="payment")
    status_id = document["status"]["id"]
    status_text = {17015: "ожидает вторую подпись в симуляции",
                   ACCEPTED: "принят в симуляции", 17041: "исполнен в симуляции"}[status_id]
    return {"text": f"Платёж №{document['id']} {status_text}.", "outcome": "accepted",
            "documentId": document["id"], "statusId": document["status"]["id"]}


def unknown_payment(session_id, preview_id):
    audit("payment.result.unknown", draftVersion=str(preview_id), errorCode="STATUS_UNAVAILABLE")
    remember_reason(session_id, "Статус документа проверить не удалось. Повторная запись остановлена.")
    return JSONResponse({"text": "Статус неизвестен. Отправка остановлена. Уточните статус у оператора демо.",
                         "outcome": "unknown"}, status_code=503)


def payment_problem(session_id: UUID | None, text: str, reason: str):
    remember_reason(session_id, reason)
    return {"text": text}


def preview_reply(session_id, source_id, fields, replaces=None, *, selected_origin=None):
    try:
        preview_id = store.save_preview(session_id, source_id, fields, replaces)
    except store.PaymentConflict as error:
        return payment_problem(UUID(session_id), str(error),
                               "Состояние платежа изменилось. По этому запросу новое превью не создано.")
    origin = selected_origin or (f"Взял реквизиты из исполненного документа №{source_id}."
              if source_id else "Сверил получателя со справочником. Сумма и назначение взяты из запроса.")
    reason = f"{origin} Счёт списания проверен по демо-профилю. Превью ждёт подтверждения."
    if replaces is not None:
        reason = f"Обновил превью по вашей правке. {origin} Предыдущая версия больше не может быть подтверждена."
    amount = fields[AMOUNT].replace(".", ",")
    amount_source = (f"В карточке указано {amount} BYN. Исходные реквизиты получены через API истории по документу №{source_id}."
                     if source_id else f"Сумма {amount} BYN взята из вашего запроса.")
    remember_reason(UUID(session_id), reason, topic="payment", amount_source=amount_source)
    audit("payment.preview", draftVersion=preview_id, documentId=source_id)
    text = (
        (f"Превью повтора платежа №{source_id}\n" if source_id else "Превью нового платежа\n")
        +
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


async def select_account(request: Request, session_id: UUID, selection: AccountSelection, choice: int, *,
                         profile=None, replacing=None):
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
    fields = {**selection.fields, PAYER: payer_number, "COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE": str(payer["currency"]["code"])}
    reply = preview_reply(str(session_id), selection.source_id, fields, replacing, selected_origin=selection.origin)
    if "paymentPreview" in reply:
        account_selections.pop(session_id, None)
    return reply


def recipient_details(counterparty):
    return {
        RECIPIENT: counterparty["name"], RECIPIENT_UNP: counterparty["unp"],
        PAYEE: counterparty["account"], RECIPIENT_BIC: counterparty["bic"],
        RECIPIENT_BANK: counterparty["bank"],
    }


def valid_payment_fields(fields):
    return (all(fields.get(key) for key in PAYMENT_FIELDS)
            and valid_iban(fields[PAYEE])
            and bool(re.fullmatch(r"[A-Z]{4}BY[A-Z0-9]{2}(?:[A-Z0-9]{3})?", fields[RECIPIENT_BIC]))
            and bool(re.fullmatch(r"[0-9]{9}", fields[RECIPIENT_UNP]))
            and valid_amount(fields[AMOUNT]))


async def prepare_accounts(request, session_id, source_id, fields, choice, *, origin=None):
    if not valid_payment_fields(fields):
        return payment_problem(session_id, "Реквизиты не прошли проверку. Выберите другой документ.",
                               "Проверил IBAN, БИК, УНП и сумму. Превью не создано.")
    try:
        profile = await fetch_profile(request)
    except httpx.HTTPError:
        return payment_problem(session_id, "Профиль клиента сейчас недоступен. Повторите запрос позже.",
                               "API профиля не ответил, поэтому не могу проверить доступные счета.")
    accounts = tuple(number for number in profile["accounts"] if number in ACCOUNTS)
    if not accounts:
        return payment_problem(session_id, "В профиле нет доступного счёта списания.",
                               "API профиля не вернул счёт, доступный для повтора платежа.")
    selection = AccountSelection(source_id, fields, accounts, origin)
    store.supersede_pending(str(session_id))
    account_selections[session_id] = selection
    if choice is not None or len(accounts) == 1:
        reply = await select_account(request, session_id, selection, choice if choice is not None else 1, profile=profile)
        return {"clearPaymentPreview": True, **reply}
    remember_reason(session_id, "API профиля вернул несколько счетов. Нужно указать счёт списания для превью.")
    lines = [f"Укажите счёт списания для повтора платежа №{source_id}:"
             if source_id else "Укажите счёт списания для нового платежа:"]
    lines.extend(f"Счёт {index} •••• {number[-4:]}" for index, number in enumerate(accounts, 1))
    return {"text": "\n".join(lines), "clearPaymentPreview": True}


async def respond_to_new_payment(prompt: str, request: Request, session_id: UUID | None, *, from_tool=False):
    if session_id is None:
        return None
    command = from_tool or NEW_PAYMENT.match(prompt.strip())
    pending = new_payments.get(session_id)
    if not command and pending is None:
        return None
    text = prompt.strip()
    if not command:
        detail = INPUT_AMOUNT.fullmatch(text) or re.match(
            r"^(?:назначение|со?\s+сч[её]та|ооо|оао|зао|чуп|ип|cp-\d{3}|\d{9})\b", text, re.I,
        )
        name = (re.fullmatch(r"[а-яёa-z-]+[.!]?", text, re.I)
                and matched_counterparties(directory["counterparties"], text))
        if not (detail or name):
            return None
    if command:
        pending = NewPayment()
        store.supersede_pending(str(session_id))
        account_selections.pop(session_id, None)
        recipient_selections.pop(session_id, None)
    choice = re.search(r"\bсо?\s+сч[её]та\s+([0-9]{1,2})\b", text, re.I)
    if choice:
        pending = replace(pending, account_choice=int(choice[1]))
        text = text[:choice.start()] + text[choice.end():]
    purpose = re.search(r"\bназначение\s*[:—-]?\s*(.+)$", text, re.I)
    if purpose:
        pending = replace(pending, purpose=purpose[1].strip())
        text = text[:purpose.start()].strip()
    value = next((match for match in INPUT_AMOUNT.finditer(text)
                  if match["currency"] or INPUT_AMOUNT.fullmatch(text)), None)
    if value:
        number = amount_from_match(value)
        if not valid_transfer_amount(number) or (value["currency"] and value["currency"].upper() != "BYN"):
            new_payments[session_id] = replace(pending, amount=None)
            return {**payment_problem(session_id, "Укажите положительную сумму в BYN с точностью до копеек.",
                                      "Сумма не прошла проверку. Банковская запись не выполнена."),
                    "clearPaymentPreview": True}
        pending = replace(pending, amount=f"{number:.2f}")
    try:
        parties = await fetch_counterparties(request)
    except httpx.HTTPError:
        new_payments[session_id] = pending
        return payment_problem(session_id, "Справочник недоступен. Повторите подготовку позже.",
                               "API не ответил, поэтому получатель не подтверждён.")
    unps = matched_counterparties(parties, text)
    if len(unps) == 1:
        pending = replace(pending, unp=unps[0])
    elif len(unps) > 1:
        pending = replace(pending, unp=None)
    new_payments[session_id] = pending
    party = next((item for item in parties if item["unp"] == pending.unp), None)
    missing = []
    if not party:
        missing.append("точное название или УНП получателя")
    if not pending.amount:
        missing.append("сумму в BYN")
    if not pending.purpose or len(pending.purpose) > 140:
        missing.append("назначение (до 140 символов, например «Назначение: оплата заказа»)")
    if missing:
        return {**payment_problem(session_id, f"Для оплаты укажите {', '.join(missing)}.",
                                  "Для нового платежа не хватает проверяемых параметров: " + ", ".join(missing) + "."),
                "clearPaymentPreview": True}
    if account["customerCreatorId"] is None:
        return payment_problem(session_id, "Для этого демо-профиля нет сведений об инициаторе платежа.",
                               "В архиве не указан один подтверждённый идентификатор инициатора. Запись остановлена.")
    try:
        profile = await fetch_profile(request)
    except httpx.HTTPError:
        return payment_problem(session_id, "Профиль недоступен. Попробуйте продолжить позже.",
                               "Не смог проверить владельца счёта. Банковская запись не выполнялась.")
    fields = {
        "PAYMENT_TYPE": "1", "PAYMENT_URGENCY": "21", "CHARGES_TYPE": "1",
        "COMMON_COLUMNS_CUSTOMER_UNP": profile["unp"],
        "COMMON_COLUMNS_CONTRAGENT_BANK_COUNTRY_CODE": "112",
        "COMMON_COLUMNS_DOC_DATE": datetime.now(MINSK).strftime("%d.%m.%Y"),
        AMOUNT: pending.amount, PURPOSE: pending.purpose, **recipient_details(party),
    }
    new_payments.pop(session_id, None)
    return await prepare_accounts(request, session_id, 0, fields, pending.account_choice)


async def respond_to_payment(prompt: str, request: Request, session_id: UUID | None, simulate_failure: bool, *, from_tool=False):
    text = re.sub(r"^пожалуйста,?\s+", "", prompt.strip(), flags=re.IGNORECASE)
    command = text.casefold()
    selection = account_selections.get(session_id)
    recipient_selection = recipient_selections.get(session_id)
    if session_id and re.fullmatch(r"(?:нет|отмена|отмени(?:те)?|не отправляй(?:те)?)[.!]?", command):
        cancelled = store.cancel_unsubmitted(str(session_id))
        if selection or recipient_selection or cancelled or new_payments.get(session_id):
            account_selections.pop(session_id, None)
            recipient_selections.pop(session_id, None)
            new_payments.pop(session_id, None)
            if cancelled and cancelled["scenario_id"]:
                start_turn(session_id, scenario_id=cancelled["scenario_id"])
            audit("payment.decision", draftVersion=cancelled["id"] if cancelled else None,
                  documentId=cancelled["document_id"] if cancelled else None, confirmationDecision="declined")
            details = ("Ранее был создан черновик. Симулятор не принял его, дальнейшая отправка заблокирована."
                       if cancelled and cancelled["document_id"] else "Документ по этому превью не создавался.")
            remember_reason(session_id, f"Подготовка платежа отменена. {details}")
            return {"text": "Подготовка платежа отменена.", "clearPaymentPreview": True}
    if recipient_selection and re.fullmatch(r"(?:(?:используй(?:те)?\s+)?(?:реквизиты\s+)?из\s+)?(истории|справочника)[.!]?", command):
        source = "directory" if "справочника" in command else "history"
        try:
            directory = await fetch_counterparties(request)
        except httpx.HTTPError:
            return payment_problem(session_id, "Справочник недоступен. Повторите выбор реквизитов позже.",
                                   "Нельзя перепроверить счёт получателя перед превью.")
        matches = [party for party in directory if party["unp"] == recipient_selection.fields[RECIPIENT_UNP]]
        if len(matches) != 1 or recipient_details(matches[0]) != recipient_selection.directory_fields:
            recipient_selections.pop(session_id, None)
            return payment_problem(session_id, "Реквизиты изменились. Запросите подготовку повтора заново.",
                                   "Данные справочника изменились после уточнения получателя.")
        fields = dict(recipient_selection.fields)
        if source == "directory":
            fields.update(recipient_selection.directory_fields)
        recipient_selections.pop(session_id, None)
        audit("payment.recipient.selected", source=source, documentId=recipient_selection.source_id)
        label = "справочник" if source == "directory" else "история"
        return await prepare_accounts(request, session_id, recipient_selection.source_id, fields,
                                      recipient_selection.account_choice,
                                      origin=f"При расхождении реквизитов вы указали источник «{label}» для документа №{recipient_selection.source_id}.")
    choice = re.fullmatch(r"(?:сч[её]т\s*)?(\d{1,2})[.!]?", command)
    if selection and choice:
        return await select_account(request, session_id, selection, int(choice[1]))
    if selection and re.match(r"^сч[её]т\b", command):
        return payment_problem(session_id, f"Укажите номер счёта от 1 до {len(selection.accounts)}.",
                               "В ответе нет допустимого номера счёта. Превью не создано.")
    if session_id and re.fullmatch(r"да[.!]?", command) and store.pending_preview(str(session_id)):
        return payment_problem(session_id, "Используйте кнопки под актуальным превью, чтобы подтвердить платёж или отказаться.",
                               "Согласие или отказ фиксируются кнопкой на карточке конкретного платежа. Текстовая реплика не меняет статус.")
    repeat = re.match(r"^(?:повтори(?:те)?|подготовь(?:те)?\s+повтор)\b", command)
    edit = re.match(r"^измени(?:те)?\s+(сумму|назначение|сч[её]т|получателя)\b(?:\s+на\b)?\s*", command)
    if re.match(r"^измени(?:те)?\s+(?:реквизит|валют)", command):
        return payment_problem(session_id,
                               "Укажите сумму, назначение, счёт или получателя. Демо поддерживает платежи в BYN.",
                               "Изменение валюты и произвольных реквизитов недоступно в этом сценарии.")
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
        if edit[1] in {"счёт", "счет"}:
            if not re.fullmatch(r"[0-9]{1,2}", value):
                return payment_problem(session_id, "Укажите номер счёта, например «Измени счёт на 2».",
                                       "Без проверяемого номера счёта действующее превью не изменилось.")
            try:
                profile = await fetch_profile(request)
            except httpx.HTTPError:
                return payment_problem(session_id, "Профиль недоступен, повторите изменение позже.",
                                       "API профиля не ответил. Действующее превью не изменилось.")
            return await select_account(request, session_id,
                                        AccountSelection(previous["source_id"], fields, tuple(profile["accounts"])),
                                        int(value), profile=profile, replacing=previous["id"])
        if edit[1] == "получателя":
            try:
                unps = await find_counterparties(request, value)
                parties = await fetch_counterparties(request)
            except httpx.HTTPError:
                return payment_problem(session_id, "Справочник недоступен, повторите изменение позже.",
                                       "API контрагентов не ответил. Действующее превью не изменилось.")
            matches = [party for party in parties if party["unp"] in unps]
            if len(matches) != 1:
                return payment_problem(session_id, "Уточните точное имя или УНП одного получателя.",
                                       "Справочник не подтвердил одного получателя. Действующее превью не изменилось.")
            fields.update(recipient_details(matches[0]))
            if not valid_payment_fields(fields):
                return payment_problem(session_id, "Реквизиты получателя не прошли проверку. Укажите другого.",
                                       "В новом наборе реквизитов есть недопустимые значения.")
            return preview_reply(str(session_id), previous["source_id"], fields, previous["id"])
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

    account_selections.pop(session_id, None)
    recipient_selections.pop(session_id, None)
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
    if not (valid_amount(fields[AMOUNT] or "") and fields.get(RECIPIENT_UNP)):
        return payment_problem(session_id, "В исходном платеже есть неполные или некорректные реквизиты. Выберите другой документ.",
                               "Реквизиты из истории не прошли проверку. Превью не создано.")
    fields[AMOUNT] = f"{Decimal(fields[AMOUNT]):.2f}"
    fields["COMMON_COLUMNS_DOC_DATE"] = datetime.now(MINSK).strftime("%d.%m.%Y")
    try:
        parties = await fetch_counterparties(request)
    except httpx.HTTPError:
        return payment_problem(session_id, "Справочник недоступен. Повторите запрос позже.",
                               "Не смог сверить данные получателя, поэтому превью не сформировано.")
    matching = [party for party in parties if party["unp"] == fields[RECIPIENT_UNP]]
    choice = int(explicit_choice[1]) if explicit_choice else None
    if len(matching) != 1:
        store.supersede_pending(str(session_id))
        reply = payment_problem(session_id, "Не удалось однозначно сверить получателя со справочником. Выберите другой документ.",
                                "УНП из платежа не сопоставился с одной записью справочника.")
        return {**reply, "clearPaymentPreview": True}
    current = recipient_details(matching[0])
    comparable = (RECIPIENT, PAYEE, RECIPIENT_BIC)
    if any(str(fields.get(key) or "").strip().casefold() != str(current[key] or "").strip().casefold()
           for key in comparable):
        store.supersede_pending(str(session_id))
        recipient_selections[session_id] = RecipientSelection(source["id"], fields, current, choice)
        audit("payment.recipient.conflict", documentId=source["id"], errorCode="RECIPIENT_DETAILS_DIFFER")
        remember_reason(session_id, f"Реквизиты документа №{source['id']} расходятся со справочником. Ожидаю явного выбора источника.")
        message = (f"Реквизиты получателя в платеже №{source['id']} расходятся со справочником.\n"
                   f"Из истории: {fields[RECIPIENT]}, IBAN {fields[PAYEE]}, БИК {fields[RECIPIENT_BIC]}.\n"
                   f"Из справочника: {current[RECIPIENT]}, IBAN {current[PAYEE]}, БИК {current[RECIPIENT_BIC]}.\n"
                   "Укажите «Из истории» или «Из справочника». Затем подтвердите новое превью.")
        return {"text": message, "clearPaymentPreview": True,
                "choices": ["Из истории", "Из справочника"]}
    return await prepare_accounts(request, session_id, source["id"], fields, choice)
