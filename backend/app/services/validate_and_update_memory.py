# import json

# def validate_json_response(text):
#     """Пытается найти и валидировать JSON в ответе модели"""
#     try:
#         # Ищем JSON-блок между ```json ... ```
#         if "```json" in text:
#             json_str = text.split("```json")[1].split("```")[0].strip()
#         else:
#             # Ищем JSON с начала строки
#             json_str = text.strip()
        
#         parsed = json.loads(json_str)
#         return parsed
#     except:
#         return None
    

import json
import regex as re
import os
import torch
from datetime import datetime
from decimal import Decimal, InvalidOperation
from app.agent.memory import AgentMemory
from app.agent.transfer_intake import valid_transfer_amount
from app.agent.prompt_builder import prompt_builder

# Рекурсивное регулярное выражение — ищет вложенные JSON
RE_JSON = re.compile(r"\{(?:[^{}]|(?R))*\}")

LOG_PATH = os.path.join("logs", "invalid_json.log")
os.makedirs("logs", exist_ok=True)

def log_error(error_type: str, text: str):
    """Записывает ошибку JSON-парсинга в лог"""
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now().isoformat()}] [{error_type}] {text[:500]}\n\n")


def try_fix_json(text: str):
    """
    Пробует аккуратно 'дочистить' JSON:
    - обрезает текст до последней закрывающей скобки
    - добавляет недостающие '}'
    """
    start = text.find("{")
    end = text.rfind("}")
    if start == -1:
        return None
    if end == -1:
        # добавляем закрывающую скобку
        return text[start:] + "}"
    return text[start:end + 1]

def validate_and_update_memory(agent_output: str, memory: AgentMemory):
    """
    Парсит JSON из текста, обновляет память и возвращает кортеж:
    - parsed_json: (финальный JSON или clarification)
    - error: None если успешно, иначе код ошибки
    """
    match = RE_JSON.search(agent_output)
    if not match:
        log_error("no_json", agent_output)
        return None, "no_json"

    json_str = match.group(0)

    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError:
        # Попробуем подправить и загрузить снова
        fixed = try_fix_json(json_str)
        if fixed:
            try:
                parsed = json.loads(fixed)
            except json.JSONDecodeError:
                log_error("invalid_json", agent_output)
                return None, "invalid_json"
        else:
            log_error("invalid_json", agent_output)
            return None, "invalid_json"
        
    # Проверяем, что это словарь
    # Финальный JSON (с intent, action, entity, parameters)
    if isinstance(parsed, dict) and all(k in parsed for k in ["intent", "action", "entity", "parameters"]):
        if not isinstance(parsed["parameters"], dict):
            log_error("invalid_structure_parameters", agent_output)
            return None, "invalid_structure_parameters"
        
        # ВАЛИДАЦИЯ: проверяем, что обязательные поля заполнены
        params = parsed["parameters"]
        intent = parsed.get("intent", "")
        
        # Для платежей и переводов обязательны: account, amount, currency, recipient
        if intent in ["платеж", "перевод", "платёж"]:
            required_fields = ["account", "amount", "currency", "recipient"]
            missing_fields = []
            
            for field in required_fields:
                value = params.get(field)
                if value is None or value == "" or value == "null":
                    missing_fields.append(field)
            
            if "amount" not in missing_fields:
                try:
                    amount = Decimal(str(params["amount"]).replace(",", "."))
                except InvalidOperation:
                    return None, "invalid_payment_amount"
                if not valid_transfer_amount(amount):
                    return None, "invalid_payment_amount"

            if missing_fields:
                # Модель вернула финальный JSON с пустыми полями — это ошибка!
                # Возвращаем ошибку, чтобы система задала вопрос
                log_error("missing_required_fields", f"Missing: {missing_fields}, JSON: {agent_output}")
                return None, f"missing_required_fields:{missing_fields[0]}"
        
        # Финальный JSON валиден
        # НЕ сохраняем здесь - сохраним в main.py после исправления данными из payment_data
        return parsed, None

    # Уточняющий JSON (clarification)
    if isinstance(parsed, dict) and parsed.get("status") == "clarification_required":
        # Clarification можно сохранять сразу - это не данные платежа
        memory.add("agent", json.dumps(parsed, ensure_ascii=False))
        return parsed, None
        
    # Если это просто словарь без нужных ключей
    log_error("unexpected_json_structure", json_str)
    return None, "unexpected_json_structure"


def regenerate_response_if_invalid(model, tokenizer, memory, error_code: str, max_retries: int = 2):
    """
    Если JSON невалидный — добавляем системное сообщение и пробуем перегенерацию.
    Возвращает (json_response, error)
    """
    from transformers import TextIteratorStreamer
    import threading

    if max_retries <= 0:
        return None, f"too_many_retries_after_{error_code}"

    correction_prompt = (
        f"Твой предыдущий ответ содержал ошибку JSON ({error_code}). "
        "Пожалуйста, сгенерируй корректный JSON в следующем формате:\n"
        "{'intent': str, 'action': str, 'entity': str, 'parameters': dict}"
        "Задай уточняющие вопросы по каждому параметру JSON, если ты не знаешь какое значение туда подставить"
    )
    memory.add("system", correction_prompt)
    full_prompt = prompt_builder(memory)

    inputs = tokenizer(full_prompt, return_tensors="pt").to(model.device)
    streamer = TextIteratorStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)

    thread = threading.Thread(target=model.generate, kwargs=dict(
        **inputs,
        streamer=streamer,
        max_new_tokens=512,
        temperature=0.2,
        top_p=0.9,
        top_k=40,
        do_sample=True,
        repetition_penalty=1.1,
        pad_token_id=tokenizer.eos_token_id,
        eos_token_id=tokenizer.eos_token_id
    ))
    thread.start()

    output = ""
    json_found = False
    
    # Читаем токены с проверкой JSON на каждом шаге
    for token in streamer:
        output += token
        
        # Проверяем JSON после каждого токена, если уже есть открывающая скобка
        if not json_found and "{" in output and "}" in output:
            try:
                json_start = output.find('{')
                json_end = output.rfind('}') + 1
                if json_end > json_start:
                    json_str = output[json_start:json_end]
                    parsed_json, err = validate_and_update_memory(json_str, memory)
                    
                    if parsed_json and not err:
                        # Нашли валидный JSON - останавливаемся
                        json_found = True
                        output = json_str  # Используем только JSON часть
                        break
            except:
                pass

    parsed_json, err = validate_and_update_memory(output, memory)

    if err and max_retries > 0:
        return regenerate_response_if_invalid(model, tokenizer, memory, err, max_retries - 1)

    return parsed_json, err