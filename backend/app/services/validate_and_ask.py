import json
import re
from backend.app.agent.memory import AgentMemory
from pydantic import BaseModel, ValidationError

RE_JSON = re.compile(r"\{(?:[^{}]|(?R))*\}")

# Определяем базовую структуру платежа
class PaymentJSON(BaseModel):
    amount: float
    currency: str
    title: str
    source: str

ALLOWED_CURRENCIES = ["840", "978", "643", "933", "156"]

# Используем память агента
memory = AgentMemory()

def validate_and_update_memory(agent_text: str):
    """
    Валидируем JSON из ответа модели и обновляем память.
    Если JSON неполный, возвращаем структуру для уточнения.
    """
    match = RE_JSON.search(agent_text)
    if not match:
        return None, "JSON not found"

    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None, "Invalid JSON"

    # Проверяем финальный JSON
    if all(k in parsed for k in ["amount", "currency", "title", "source"]):
        # финальный ответ
        memory.add("agent", parsed)
        return parsed, None

    # Проверяем JSON уточнения
    if parsed.get("status") == "clarification_required":
        memory.add("agent", parsed)
        return parsed, None

    # Если есть ошибки или недостающие поля
    missing = [k for k in ["amount", "currency", "title", "source"] if k not in parsed]
    if missing:
        clarification = {
            "status": "clarification_required",
            "missing_field": missing[0],  # спрашиваем одно поле за раз
            "question": f"Укажите, пожалуйста, {missing[0]} платежа?"
        }
        memory.add("agent", clarification)
        return clarification, "missing fields"

    return None, "Unknown format"

