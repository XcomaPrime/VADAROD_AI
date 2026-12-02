import json
import logging
import os
import re
from datetime import datetime, timezone
from http import HTTPStatus
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse


router = APIRouter()
logger = logging.getLogger("uvicorn.error")
fixtures = Path(__file__).with_name("fixtures")
directory = json.loads((fixtures / "demo_directory.json").read_text(encoding="utf-8"))
payment_settings = json.loads((fixtures / "demo_payment_account.json").read_text(encoding="utf-8"))
CLIENT_ID = directory["profile"]["id"]
PROFILE_PATH = f"/api/v1/clients/{CLIENT_ID}"
ACCOUNTS = {item["accountNumber"]: item for item in payment_settings["accounts"]}
DEFAULT_ACCOUNT = payment_settings["defaultAccountNumber"]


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
    if os.getenv("BANK_ENABLE_DEMO_FAILURE") == "1" and request.headers.get("X-Demo-Failure") == "balance":
        return bank_error(request, HTTPStatus.BAD_GATEWAY, "Simulated balance service failure")
    return {"accountNumber": account_number, "clientId": CLIENT_ID, "balance": account["balance"],
            "currency": {"code": account["currencyCode"], "alphaCode": "BYN"}}


async def fetch_balance(request: Request, simulate_failure: bool, account_number: str = DEFAULT_ACCOUNT):
    request_id = str(uuid4())
    headers = {"X-Request-ID": request_id}
    if simulate_failure:
        headers["X-Demo-Failure"] = "balance"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=request.app), base_url="http://bank-mock") as client:
        response = await client.get(f"/api/v1/accounts/{account_number}/balance", headers=headers)
    logger.info(json.dumps({"event": "bank.balance.read", "requestId": request_id,
                           "endpoint": "/api/v1/accounts/{accountNumber}/balance", "status": response.status_code}))
    return response.raise_for_status().json()

async def fetch_directory(request: Request, suffix: str, event: str):
    request_id = str(uuid4())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=request.app), base_url="http://bank-mock") as client:
        response = await client.get(PROFILE_PATH + suffix, headers={"X-Request-ID": request_id})
    logger.info(json.dumps({"event": event, "requestId": request_id,
                           "endpoint": PROFILE_PATH + suffix, "status": response.status_code}))
    return response.raise_for_status().json()


async def fetch_profile(request: Request):
    return await fetch_directory(request, "", "bank.profile.read")


async def find_counterparties(request: Request, text: str):
    matches = []
    for counterparty in await fetch_directory(request, "/counterparties", "bank.counterparties.read"):
        name = re.sub(r"^ооо\s+", "", counterparty["name"].casefold()).strip('«»" ')
        aliases = [re.escape(alias) for alias in (counterparty["counterparty_id"].casefold(), counterparty["unp"], name)]
        if name.endswith("а"):
            aliases.append(re.escape(name[:-1]) + r"(?:ы|е|у|ой|ою)")
        if re.search(rf"(?<!\w)(?:{'|'.join(aliases)})(?!\w)", text.casefold()):
            matches.append(counterparty["unp"])
    return tuple(dict.fromkeys(matches))
