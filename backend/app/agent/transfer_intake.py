import re
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

from app.bank_context import SessionValues, remember_reason


TRANSFER = re.compile(
    r"(?:пожалуйста,?\s+)?(?:переведи(?:те)?|перечисли(?:те)?|скинь(?:те)?|"
    r"оплати(?:те)?|заплати(?:те)?|сделай(?:те)?\s+перевод)\b", re.IGNORECASE,
)
AMOUNT = re.compile(
    r"(?<![\w.,№])(?P<amount>(?:[-−–—+]\s*)?(?:[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3})+|[0-9]+)"
    r"(?:[.,][0-9]+)?)(?!\w|[.,][0-9])(?:\s*(?P<currency>BYN|RUB|USD|EUR)\b)?", re.IGNORECASE,
)
RECIPIENT_LABEL = re.compile(r"\b(?:получатель|получателю|в пользу)\s*[:–-]?\s*(.+)", re.IGNORECASE)
ACCOUNT = re.compile(r"\s+(?:со?\s+.*(?:сч[её]т|карт)|по\s+реквизитам).*", re.IGNORECASE)
STOP_WORDS = {"деньги", "денег", "сумма", "привет", "да", "нет", "пока", "спасибо"}
GENERIC_RECIPIENT = re.compile(r"(?:получател|контрагент|поставщик|клиент|компани)\w*", re.I)
RECIPIENT_REPLY = re.compile(
    r"(?:[А-ЯЁA-Z][а-яёa-z-]+(?:\s+[А-ЯЁA-Z][а-яёa-z-]+){1,2}|[а-яёa-zА-ЯЁA-Z-]+"
    r"|(?i:ооо|оао|зао|чуп|ип)\s+.+|(?i:cp)-\d{3}|\d{9})[.!]?"
)


@dataclass(frozen=True)
class PendingTransfer:
    amount: Decimal | None = None
    currency: str | None = None
    recipient: str | None = None


pending_transfers = SessionValues("transfer_intake", PendingTransfer)


def remember_transfer(session_id: UUID | None, transfer: PendingTransfer):
    if session_id is not None:
        pending_transfers[session_id] = transfer


def amount_from_match(match: re.Match):
    value = re.sub(r"\s", "", match["amount"]).replace(",", ".")
    return Decimal(value.translate(str.maketrans("−–—", "---")))


def valid_transfer_amount(amount: Decimal):
    return amount.is_finite() and 0 < amount < Decimal("1000000000000") and amount.as_tuple().exponent >= -2


def is_recipient_reply(text: str):
    return (not text.endswith("?") and text.casefold().strip(" .!") not in STOP_WORDS
            and bool(RECIPIENT_LABEL.match(text) or RECIPIENT_REPLY.fullmatch(text)))


def recipient_from_text(text: str):
    text = text.strip(" «»\".,!?")
    if named := RECIPIENT_LABEL.search(text):
        text = named[1]
    text = ACCOUNT.sub("", " " + text).strip(" ,")
    text = re.sub(r"\b(?:деньги|денег|пожалуйста|сумма|на сумму|(?:белорусск\w*\s+|российск\w*\s+)?"
                  r"рубл\w*|доллар\w*|евро|BYN|RUB|USD|EUR)\b",
                  "", text, flags=re.IGNORECASE).strip(" ,")
    if re.match(r"(?:когда|как|сколько|хочу|найти|найди|покажи|объясни|почему)\b", text, re.IGNORECASE):
        return None
    if (text.casefold() not in STOP_WORDS and not GENERIC_RECIPIENT.fullmatch(text)
            and re.fullmatch(r"[а-яёa-z][а-яёa-z «»\".'-]{1,79}", text, re.IGNORECASE)):
        return text
    return None


def respond_to_transfer(prompt: str, session_id: UUID | None, *,
                        from_intent=False, amount_text=None, recipient_text=None):
    text = prompt.strip()
    command = TRANSFER.match(text)
    previous = pending_transfers.get(session_id)
    if not command and not from_intent:
        amount_reply = re.sub(r"^сумма\s*:?\s*", "", text, flags=re.I)
        if previous is None or not (AMOUNT.fullmatch(amount_reply.rstrip(".!")) or is_recipient_reply(text)):
            return None
    content = text[command.end():].strip() if command else text
    current = PendingTransfer() if command or from_intent else previous
    if from_intent:
        amount_hint = (amount_text or "").strip().casefold()
        candidates = list(AMOUNT.finditer(text))
        match = next((item for item in candidates if amount_hint in {
            item[0].casefold(), item["amount"].casefold(),
        }), None)
        if not amount_hint and len(candidates) == 1 and candidates[0]["currency"]:
            match = candidates[0]
        name = (recipient_text or "").strip()
        content = name if name and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.I) else ""
    else:
        match = None if RECIPIENT_LABEL.match(content) else AMOUNT.search(content)
    valid_amount = True
    if match:
        amount = amount_from_match(match)
        valid_amount = valid_transfer_amount(amount)
        currency = match["currency"]
        current = replace(current, amount=amount if valid_amount else None, currency=currency.upper() if currency else current.currency)
        if not from_intent:
            content = content[:match.start()] + content[match.end():]
    recipient = recipient_from_text(content) if command or current.recipient is None else None
    if recipient:
        current = replace(current, recipient=recipient)
    if not command and not from_intent and not match and not recipient:
        return None
    if not valid_amount:
        remember_transfer(session_id, current)
        remember_reason(session_id, "Сумма перевода должна быть положительной, с точностью до копеек и в допустимом диапазоне. Введённую сумму я не сохранил.")
        return {"text": "Укажите положительную сумму перевода с точностью до копеек, например 125,00 BYN."}

    if current.amount is not None and current.recipient:
        if session_id is not None:
            pending_transfers.pop(session_id, None)
        if command and not from_intent:
            return None
        amount = f"{current.amount:.2f}".replace(".", ",")
        suffix = f" {current.currency}" if current.currency else ""
        remember_reason(session_id, "Использовал сумму и получателя, которые вы указали в этой сессии. Банковская операция не запускалась.")
        return {"text": f"Собрал параметры перевода.\nСумма: {amount}{suffix}\nПолучатель: {current.recipient}"}

    remember_transfer(session_id, current)
    missing = "сумму и получателя" if current.amount is None and not current.recipient else (
        "сумму" if current.amount is None else "получателя"
    )
    remember_reason(session_id, f"Для подготовки перевода мне нужно знать {missing}. Эти данные ещё не указаны.")
    return {"text": f"Укажите {missing} перевода."}
