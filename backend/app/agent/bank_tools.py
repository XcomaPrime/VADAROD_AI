import re

import httpx


TOOL_DESCRIPTIONS = {
    "search_history": "Найти исполненный платёж, дату, сумму или назначение прошлой оплаты, например «Когда я в последний раз рассчитывался с поставщиком?»",
    "prepare_repeat": "Подготовить превью повтора уже совершённого платежа. Подходит только для явно повторной оплаты или ссылки на исторический платёж. Отправка недоступна.",
    "forecast_balance": "Получить остаток по демо-счёту, проверить достаточность денег для будущих расходов или вычислить прогноз.",
    "explain_result": "Объяснить, на чём основан предыдущий банковский результат либо почему агент задал вопрос или сообщил об ошибке.",
}
TOOLS = [
    {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }}
    for name, description in TOOL_DESCRIPTIONS.items()
]
SYSTEM = (
    "Ты выбираешь банковский инструмент по смыслу русской реплики. "
    "Вызови не больше одного подходящего инструмента и не передавай аргументы: "
    "сервер сам извлечёт их из исходной реплики. Если действие не подходит, не вызывай инструмент. "
    "Приветствия, новые переводы без связи с прошлой оплатой и запросы о разработке не требуют инструмента. "
    "Подтверждение отправки никогда не является инструментом."
)


async def choose_bank_tool(base_url: str, model: str, prompt: str, *, provider: str = "ollama"):
    # Social messages need one generation, not a tool-selection pass followed by another.
    if re.fullmatch(r"\s*(?:привет|здравствуй(?:те)?|добрый (?:день|вечер)|доброе утро|спасибо|благодарю|как тебя зовут|кто ты|что ты умеешь)[!?.\s]*", prompt, re.IGNORECASE):
        return None
    payload = {
        "model": model, "stream": False, "think": False, "tools": TOOLS,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
        "options": {"temperature": 0, "num_predict": 80},
    }
    endpoint = f"{base_url}/api/chat"
    if provider == "lmstudio":
        endpoint = f"{base_url}/chat/completions"
        payload.pop("think", None)
        payload.pop("options", None)
        payload.update(temperature=0, max_tokens=80)
    try:
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            response = await client.post(endpoint, json=payload)
            response.raise_for_status()
            data = response.json()
            message = data["choices"][0]["message"] if provider == "lmstudio" else data["message"]
            calls = message.get("tool_calls") or []
        if len(calls) == 1:
            function = calls[0]["function"]
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                import json
                arguments = json.loads(arguments)
            if function["name"] in TOOL_DESCRIPTIONS and not arguments:
                return function["name"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None
    return None
