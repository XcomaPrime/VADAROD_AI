import asyncio
import os
import re
import secrets
from datetime import datetime, timezone
from http import HTTPStatus
from time import monotonic
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from app.bank_context import audit, remember_reason
from app.bank_data import load_source


router = APIRouter()
source = load_source()
SOURCE_ISSUE_COUNT = sum(1 for _ in source.integrity_issues())
profiles = {profile.id: profile for profile in source.clients}
CLIENT_ID = int(os.getenv("BANK_DEMO_CLIENT_ID", "2000000020"))
if CLIENT_ID not in profiles:
    raise RuntimeError("BANK_DEMO_CLIENT_ID must refer to a profile from the bank archive")


def valid_iban(number: str):
    if not re.fullmatch(r"BY[0-9]{2}[A-Z0-9]{24}", number):
        return False
    digits = "".join(str(ord(char) - 55) if char.isalpha() else char for char in number[4:] + number[:4])
    return int(digits) % 97 == 1


def demo_account(number):
    # Preserve the original profile and balance records. The first demo
    # profile retains the checksum-only normalization of the earlier MVP.
    if CLIENT_ID != 2000000020 or valid_iban(number):
        return number
    base = number[:2] + "00" + number[4:]
    digits = "".join(str(ord(char) - 55) if char.isalpha() else char for char in base[4:] + base[:4])
    return f"{base[:2]}{98 - int(digits) % 97:02d}{base[4:]}"


def active_counterparties():
    parties = []
    for link in source.links:
        if link.clientId == CLIENT_ID:
            matches = [party for party in source.counterparties if party.counterparty_id == link.counterpartyId]
            if len(matches) == 1:
                parties.append(matches[0].model_dump())
    return parties


profile = profiles[CLIENT_ID].model_dump()
profile["accounts"] = [demo_account(number) for number in profile["accounts"]]
directory = {"profile": profile, "counterparties": active_counterparties()}
documents = next((group.documents for group in source.history if group.clientId == CLIENT_ID), [])
creators = {document.customerCreatorId for document in documents}
post_creators = {document.postClientCreatorId for document in documents}
ACCOUNTS = {
    demo_account(item.accountNumber): {
        "accountNumber": demo_account(item.accountNumber), "currencyCode": 933, "balance": f"{item.balance:.2f}",
    }
    for item in source.balances if item.clientId == CLIENT_ID and item.accountNumber in profiles[CLIENT_ID].accounts
}
DEFAULT_ACCOUNT = next(iter(ACCOUNTS), None)
if CLIENT_ID == 2000000020:
    DEFAULT_ACCOUNT = profile["accounts"][-1]
payment_settings = {
    "customerCreatorId": next(iter(creators)) if len(creators) == 1 else None,
    "postClientCreatorId": next(iter(post_creators)) if len(post_creators) == 1 else None,
    "serviceType": "INTERNET_CLIENT",
}
PROFILE_PATH = f"/api/v1/clients/{CLIENT_ID}"
_AUTHORIZATION = f"Bearer {secrets.token_urlsafe(32)}"


def mock_headers(request_id):
    return {"Authorization": _AUTHORIZATION, "X-Request-ID": request_id}


def mock_auth_status(request):
    provided = request.headers.get("Authorization", "")
    if not provided:
        return HTTPStatus.UNAUTHORIZED
    if not secrets.compare_digest(provided.encode(), _AUTHORIZATION.encode()):
        return HTTPStatus.FORBIDDEN
    return None


def bank_failure(error):
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code, f"HTTP {error.response.status_code}"
    if isinstance(error, httpx.TimeoutException):
        return 504, "таймаут"
    return None, "ошибка соединения"


def bank_recovery(code):
    if code in {401, 403}:
        return "Проверьте доступ к демо-профилю и откройте новую сессию."
    if code in {400, 422}:
        return "Проверьте параметры запроса и попробуйте ещё раз."
    if code == 404:
        return "Проверьте счёт, номер операции или профиль."
    if code == 409:
        return "Обновите состояние сценария и повторите действие с актуальной карточкой."
    return "Повторите запрос позже."


def bank_error(request: Request, status: HTTPStatus, message: str):
    return JSONResponse(
        status_code=status,
        content={"timestamp": datetime.now(timezone.utc).isoformat(), "status": status.value,
                 "error": status.phrase, "message": message, "path": request.url.path},
    )


def check_request(client_id: str, request: Request):
    try:
        UUID(request.headers.get("X-Request-ID", ""))
        parsed_client = int(client_id)
    except ValueError:
        return bank_error(request, HTTPStatus.BAD_REQUEST, "Invalid client or request ID")
    if status := mock_auth_status(request):
        return bank_error(request, status, "Invalid local mock credentials")
    if parsed_client != CLIENT_ID:
        return bank_error(request, HTTPStatus.NOT_FOUND, "Client not found")
    return None


@router.get("/api/v1/clients/{client_id}")
async def get_profile(client_id: str, request: Request):
    error = check_request(client_id, request)
    return directory["profile"] if error is None else error


@router.get("/api/v1/clients/{client_id}/counterparties")
async def get_counterparties(client_id: str, request: Request, unp: str | None = None, name: str | None = None):
    error = check_request(client_id, request)
    if error is not None:
        return error
    if (unp is not None and not unp.strip()) or (name is not None and not name.strip()):
        return bank_error(request, HTTPStatus.BAD_REQUEST, "Empty counterparty filter")
    return [item for item in directory["counterparties"]
            if (unp is None or unp == item["unp"])
            and (name is None or name.casefold() in item["name"].casefold())]


@router.get("/api/v1/accounts/{account_number}/balance")
async def get_balance(account_number: str, request: Request):
    error = check_request(str(CLIENT_ID), request)
    if error is not None:
        return error
    account = ACCOUNTS.get(account_number)
    if account is None:
        return bank_error(request, HTTPStatus.NOT_FOUND, "Account not found")
    if os.getenv("BANK_ENABLE_DEMO_FAILURE") == "1":
        match request.headers.get("X-Demo-Failure"):
            case "balance":
                return bank_error(request, HTTPStatus.BAD_GATEWAY, "Simulated balance service failure")
            case "balance-timeout":
                return bank_error(request, HTTPStatus.GATEWAY_TIMEOUT, "Simulated balance service timeout")
    return {"accountNumber": account_number, "clientId": CLIENT_ID, "balance": account["balance"],
            "currency": {"code": account["currencyCode"], "alphaCode": "BYN"}}


async def bank_read(request, path, event, endpoint, *, failure=None, filters=None):
    request_id = str(uuid4())
    headers = mock_headers(request_id)
    if failure:
        headers["X-Demo-Failure"] = failure
    started = monotonic()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=request.app), base_url="http://bank-mock") as client:
        try:
            async with asyncio.timeout(10):
                response = await client.get(path, headers=headers, params=filters)
        except (TimeoutError, httpx.TimeoutException) as error:
            audit(event, requestId=request_id, endpoint=endpoint, errorCode="TIMEOUT",
                  durationMs=round((monotonic() - started) * 1000))
            raise httpx.ReadTimeout("Local bank mock timed out") from error
    data = response.json() if response.is_success else None
    audit(event, requestId=request_id, endpoint=endpoint, status=response.status_code,
          errorCode=f"HTTP_{response.status_code}" if response.is_error else None,
          resultCount=len(data) if isinstance(data, list) else None, durationMs=round((monotonic() - started) * 1000))
    response.raise_for_status()
    return data


async def fetch_balance(request: Request, simulate_failure: bool, account_number: str | None = DEFAULT_ACCOUNT):
    return await bank_read(request, f"/api/v1/accounts/{account_number}/balance", "bank.balance.read",
                           "/api/v1/accounts/{accountNumber}/balance", failure="balance" if simulate_failure else None)

async def fetch_directory(request: Request, suffix: str, event: str):
    return await bank_read(request, PROFILE_PATH + suffix, event, "/api/v1/clients/{id}" + suffix)


async def fetch_profile(request: Request):
    return await fetch_directory(request, "", "bank.profile.read")


async def respond_to_accounts(request: Request, session_id):
    try:
        account_numbers = (await fetch_profile(request))["accounts"]
    except httpx.HTTPError as error:
        code, status = bank_failure(error)
        remember_reason(session_id, f"API профиля недоступен ({status}). Список счетов не получен.")
        return {"text": f"Не удалось получить список счетов. {bank_recovery(code)}"}
    reason = f"API профиля клиента вернул {len(account_numbers)} счётов."
    remember_reason(session_id, reason, topic="accounts")
    if not account_numbers:
        return {"text": "В профиле демо-клиента нет счетов."}
    lines = [f"Счёт {index} · •••• {number[-4:]}" for index, number in enumerate(account_numbers, 1)]
    return {"text": "Счета демо-клиента:\n" + "\n".join(lines)}


async def fetch_counterparties(request: Request):
    return await fetch_directory(request, "/counterparties", "bank.counterparties.read")


async def find_counterparties(request: Request, text: str):
    return matched_counterparties(await fetch_counterparties(request), text)


def matched_counterparties(parties, text):
    matches = []
    for counterparty in parties:
        name = re.sub(r"^ооо\s+", "", counterparty["name"].casefold()).strip('«»" ')
        aliases = [re.escape(alias) for alias in (counterparty["counterparty_id"].casefold(), counterparty["unp"], name)]
        if name.endswith("а"):
            aliases.append(re.escape(name[:-1]) + r"(?:ы|е|у|ой|ою)")
        if re.search(rf"(?<!\w)(?:{'|'.join(aliases)})(?!\w)", text.casefold()):
            matches.append(counterparty["unp"])
    return tuple(dict.fromkeys(matches))


def explicit_parties(text):
    # Legal forms give the strongest boundaries in a multi-recipient request.
    pattern = (r"\b(?:ооо|зао|оао|чуп|ип)\s+[«\"“]?[\w-]+"
               r"(?:\s+(?!(?:и|или|с|по|от|за|на|до|со|повтори|скажи)\b)[\w-]+){0,2}")
    names = []
    for match in re.finditer(pattern, text, re.I):
        name = re.split(r"\s+(?:и|или|с|по|от|за|на|до|со|повтори|скажи)\b", match[0], maxsplit=1, flags=re.I)[0]
        names.append(name.strip(" «»\".,"))
    if len(names) > 1:
        return names
    if re.search(r"\b(?:и|или)\b", text, re.I):
        remainder = re.sub(r"^.*?\b(?:плат[её]ж\w*|транзакци\w*|операци\w*)\s+", "", text, count=1, flags=re.I)
        pair = re.fullmatch(r"([\w-]+)\s+(?:и|или)\s+([\w-]+)[.!?]?", remainder, re.I)
        if pair:
            return list(pair.groups())
    return names
