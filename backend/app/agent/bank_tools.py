from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError


BankIntent = Literal[
    "search_history", "prepare_repeat", "prepare_new_payment", "forecast_balance", "current_balance",
    "explain_result", "transfer_intake", "transfer_help", "general_question", "unsupported", "ambiguous",
]


class IntentDecision(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    intent: BankIntent
    answer: str | None = Field(default=None, max_length=400)
    transfer_amount: str | None = Field(default=None, max_length=40)
    transfer_recipient: str | None = Field(default=None, max_length=120)


class ToolSelectionError(Exception):
    pass


SYSTEM = """Определи намерение только по текущей реплике. Основная область — бизнес-банкинг. Учитывай опечатки и разговорную речь.
search_history — найти прошлый платёж или узнать его детали.
prepare_repeat — подготовить повтор уже совершённого платежа.
prepare_new_payment — явно запрошена подготовка нового бизнес-платежа.
forecast_balance — оценить будущий остаток или достаточность денег для будущих операций.
current_balance — показать остаток сейчас.
explain_result — объяснить предыдущий результат агента.
transfer_intake — пользователь хочет сделать перевод, в том числе когда ещё не назвал сумму или получателя. Нехватка деталей означает уточнение в процессе перевода. Не считай перевод личным без явных признаков.
transfer_help — пользователь просит объяснить порядок перевода. Намерение перевести деньги само по себе не означает запрос инструкции.
general_question — явное приветствие или обычный вопрос с понятной темой. Дай краткий ответ по-русски в поле answer.
unsupported — другое банковское действие вне возможностей демо.
ambiguous — обрывок или вопрос о неназванном «этом», «том», «так», если из реплики неясно, о чём речь. Не заменяй уточнение приветствием.
Если действие не запрошено, не выбирай банковскую операцию. Не утверждай, что операция сделана, и не выдумывай банковские данные.
Поле answer нужно только для general_question. Для transfer_intake скопируй указанные сумму с валютой и имя получателя в transfer_amount и transfer_recipient. Копируй дословно. Оставь поле пустым, если деталь отсутствует или неоднозначна. Общая роль получателя без имени не считается именем."""


async def choose_bank_tool(base_url: str, model: str, prompt: str) -> IntentDecision:
    payload = {
        "model": model, "stream": False, "think": False, "format": IntentDecision.model_json_schema(),
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "options": {"temperature": 0, "num_predict": 128},
    }
    try:
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            response = await client.post(f"{base_url}/api/chat", json=payload)
            response.raise_for_status()
        return IntentDecision.model_validate_json(response.json()["message"]["content"])
    except httpx.HTTPError as error:
        raise ToolSelectionError("OLLAMA_UNAVAILABLE") from error
    except (ValidationError, ValueError, KeyError, TypeError) as error:
        raise ToolSelectionError("OLLAMA_INVALID_RESULT") from error
