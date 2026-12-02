# from fastapi import FastAPI, Request
# from fastapi.responses import StreamingResponse
# from fastapi.middleware.cors import CORSMiddleware
# from app.agent import Agent
# import json
# import asyncio

# app = FastAPI()
# agent = Agent(model_path="./models/agent-finetuned")

# app.add_middleware(
#     CORSMiddleware,
#     allow_origins=["*"],
#     allow_methods=["*"],
#     allow_headers=["*"],
# )

# async def event_stream(user_message: str):
#     """
#     Генератор SSE: посимвольно отправляем текст
#     """
#     prompt = agent.build_prompt(user_message)
#     agent.memory.add_message("user", user_message)

#     # Генерация текста через pipeline (streaming вручную через токены)
#     output_text = ""
#     for token in agent.pipe(prompt, max_new_tokens=300)[0]["generated_text"]:
#         output_text += token
#         yield f"data: {json.dumps({'text': token})}\n\n"
#         await asyncio.sleep(0)  # позволяет event loop переключаться

#     # Сохраняем в память
#     agent.memory.add_message("agent", output_text)

# @app.get("/api/chat/stream")
# async def chat_stream(msg: str):
#     return StreamingResponse(event_stream(msg), media_type="text/event-stream")



from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import httpx
import re
from uuid import UUID
from app.agent.bank_tools import choose_bank_tool
from app.agent.transfer_intake import AMOUNT, amount_from_match, respond_to_transfer, valid_transfer_amount
from app.bank_context import explain, remember_reason
from app.bank_directory import router as bank_directory_router
from app.bank_forecast import respond_to_forecast
from app.bank_history import logger as bank_logger, respond_to_search, router as bank_history_router
from app.bank_payment import respond_to_payment, router as bank_payment_router
from app.payment_store import initialize as initialize_payment_store
from app.voice import router as voice_router
# from backend.app.model__back import generate_response
from app.agent.memory import AgentMemory
from pydantic import BaseModel
from app.logger import log_interaction
from app.agent.prompt_builder import prompt_builder
# from app.agent.core_agent import Agent
# from app.services.validate_and_update_memory import validate_json_response
from app.services.validate_and_update_memory import validate_and_update_memory
from app.services.validate_and_update_memory import validate_and_update_memory, regenerate_response_if_invalid
import json as python_json
import os


app = FastAPI(title="VADAROD AI Backend")
app.include_router(voice_router)
app.include_router(bank_directory_router)
app.include_router(bank_history_router)
app.include_router(bank_payment_router)
initialize_payment_store()
memory = AgentMemory()

# Разрешаем доступ с фронтенда
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # можно ограничить фронтенд
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "vadarod-qwen:4b")
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama")
LMSTUDIO_URL = os.getenv("LMSTUDIO_URL", "http://127.0.0.1:1234/v1").rstrip("/")
LMSTUDIO_MODEL = os.getenv("LMSTUDIO_MODEL", "sbergid")
MAX_NEW_TOKENS = 512
TEMPERATURE = 0.2
TOP_P = 0.95
TOP_K = 40

async def stream_model(system_prompt: str, user_input: str):
    if LLM_PROVIDER == "lmstudio":
        payload = {
            "model": LMSTUDIO_MODEL,
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user_input}],
            "stream": True, "temperature": 0.1, "top_p": 0.9,
            "top_k": 40, "repeat_penalty": 1.05, "max_tokens": MAX_NEW_TOKENS,
        }
        async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10), trust_env=False) as client:
            async with client.stream("POST", f"{LMSTUDIO_URL}/chat/completions", json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    event = python_json.loads(data)
                    if "error" in event:
                        raise httpx.RequestError("LM Studio generation failed")
                    choices = event.get("choices") or []
                    if choices:
                        yield choices[0].get("delta", {}).get("content") or ""
        return
    payload = {
        "model": OLLAMA_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_input},
        ],
        "stream": True,
        "think": False,
        "options": {
            "num_predict": MAX_NEW_TOKENS,
            "temperature": TEMPERATURE,
            "top_p": TOP_P,
            "top_k": TOP_K,
        },
    }
    async with httpx.AsyncClient(timeout=120, trust_env=False) as client:
        async with client.stream("POST", f"{OLLAMA_URL}/api/chat", json=payload) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line:
                    continue
                event = python_json.loads(line)
                if "error" in event:
                    raise httpx.RequestError("Ollama generation failed")
                yield event.get("message", {}).get("content", "")


class ChatRequest(BaseModel):
    message: str

# @app.post("/api/chat")
# async def chat(req: dict):
#     message = req.get("message", "")
#     result = agent.process_user_message(message)
#     return result

def extract_data_from_user_input(user_input: str, current_json: dict | None) -> dict:
    """
    Извлекает данные из ввода пользователя и обновляет текущий JSON-стейт.
    Это помогает сохранять контекст между вопросами.
    """
    import re
    
    # Базовый JSON-стейт - ПУСТОЙ, без предустановленных значений
    if current_json and current_json.get("parameters"):
        result = current_json.copy()
        params = result.get("parameters", {}).copy()
    else:
        result = {
            "intent": None,
            "action": None,
            "entity": None,
            "parameters": {
                "account": None,
                "amount": None,
                "currency": None,
                "recipient": None,
                "period": None,
                "extra": None
            }
        }
        params = result["parameters"]
    
    user_lower = user_input.lower()
    
    # Извлекаем intent и action из запроса
    intent_action_patterns = [
        # Переводы
        (r'перевод|переве[сд]', 'перевод', 'перевести'),
        (r'перечисл', 'перевод', 'перечислить'),
        # Платежи
        (r'оплат|заплат', 'платеж', 'оплатить'),
        (r'плат[иеё]ж', 'платеж', 'оплатить'),
        # Проверка баланса
        (r'балан[сц]|остат', 'проверка баланса', 'показать'),
        (r'сколько.*(?:на|осталось)', 'проверка баланса', 'показать'),
        # Выписка/история
        (r'выписк|истори|операци', 'аналитика', 'показать'),
        (r'последн.*(?:операц|платеж|перевод)', 'аналитика', 'показать'),
        # Открытие продукта
        (r'открыть|открой|откр.*карт', 'открытие продукта', 'открыть'),
        (r'заказ.*карт', 'открытие продукта', 'заказать'),
    ]
    
    for pattern, intent, action in intent_action_patterns:
        if re.search(pattern, user_lower):
            if result["intent"] is None:
                result["intent"] = intent
            if result["action"] is None:
                result["action"] = action
            break
    
    amount_match = AMOUNT.search(user_lower)
    if amount_match:
        amount = amount_from_match(amount_match)
        if valid_transfer_amount(amount):
            params["amount"] = float(amount) if amount.as_tuple().exponent < 0 else int(amount)
        elif result["intent"] in {"платеж", "перевод", "платёж"}:
            params["amount"] = None
    
    # ВАЛЮТУ НЕ ИЗВЛЕКАЕМ через regex - пусть модель определяет из контекста
    # Модель сама должна понять связь между суммой и валютой в тексте
    # Например: "100 бел руб" → amount=100, currency=933 (BYN)
    # "500 долларов" → amount=500, currency=840 (USD)
    # "2000 тенге" → amount=2000, currency=398 (KZT)
    
    # Извлекаем получателя
    recipient_patterns = [
        r'(?:маме|мама)', r'(?:папе|папа)', r'(?:жене|жена)', r'(?:мужу|муж)',
        r'(?:другу|друг)', r'(?:соседу|сосед)', r'(?:брату|брат)', r'(?:сестре|сестра)'
    ]
    for pattern in recipient_patterns:
        if re.search(pattern, user_lower):
            match = re.search(pattern, user_lower)
            if match:
                params["recipient"] = match.group(0)
                break
    
    # Сначала проверяем простые ответы (точное совпадение) - это приоритет для коротких ответов
    user_stripped = user_lower.strip()
    simple_answers = {
        'зарплатная карта': ('account', 'зарплатная карта'),
        'основной счет': ('account', 'основной счет'),
        'основной счёт': ('account', 'основной счет'),
        'кредитная карта': ('account', 'кредитная карта'),
        'дебетовая карта': ('account', 'дебетовая карта'),
        'карта': ('account', 'карта'),
        'visa classic': ('account', 'VISA Classic'),
        'visa': ('account', 'VISA'),
        # Валюты
        'byn': ('currency', 933),
        'бел руб': ('currency', 933),
        'белорусские': ('currency', 933),
        'rub': ('currency', 643),
        'рос руб': ('currency', 643),
        'российские': ('currency', 643),
        'usd': ('currency', 840),
        'доллары': ('currency', 840),
        'eur': ('currency', 978),
        'евро': ('currency', 978),
    }
    if user_stripped in simple_answers:
        field, value = simple_answers[user_stripped]
        params[field] = value
        print(f"✅ Extracted from simple_answers: {field} = {value}")
    
    # Если не нашли в simple_answers, пробуем универсальный regex
    if params.get("account") is None:
        # Ищем любое слово/фразу перед "карта/карте/карты" или "счет/счета/счёт"
        account_match = re.search(
            r'(?:с\s+|по\s+)?(\w+(?:\s+\w+)?)\s*(?:карт[аеыу]|счёт[ауе]?|счет[ауе]?)',
            user_lower
        )
        if account_match:
            account_text = account_match.group(0).strip()
            # Убираем предлог "с" или "по" в начале
            account_text = re.sub(r'^(?:с|по)\s+', '', account_text)
            params["account"] = account_text
            print(f"✅ Extracted from regex: account = {account_text}")
    
    result["parameters"] = params
    return result


@app.get("/api/chat/stream")
async def stream_chat(prompt: str, request: Request, sessionId: UUID | None = None, demoFailure: bool = False):
    args = (prompt, request, sessionId, demoFailure)
    reply = None
    if re.match(r"\s*(?:почему(?:\s+ты)?(?:\s+так)?(?:\s+решил[а]?)?|объясни(?:те)?\s+(?:результат|решение))[.!?\s]*$",
                prompt, re.IGNORECASE):
        reply = {"text": explain(sessionId)}
    if reply is None:
        reply = await respond_to_forecast(*args)
    if reply is None:
        reply = await respond_to_payment(*args)
    if reply is None:
        search_reply = await respond_to_search(*args)
        if search_reply is not None:
            reply = {"text": search_reply}
    if reply is None:
        reply = respond_to_transfer(prompt, sessionId)
    if reply is None:
        tool = await choose_bank_tool(
            LMSTUDIO_URL if LLM_PROVIDER == "lmstudio" else OLLAMA_URL,
            LMSTUDIO_MODEL if LLM_PROVIDER == "lmstudio" else OLLAMA_MODEL, prompt,
            provider=LLM_PROVIDER,
        )
        if tool:
            bank_logger.info(python_json.dumps({"event": "agent.bank_tool", "tool": tool}))
        if tool == "search_history":
            reply = {"text": await respond_to_search(*args, from_tool=True)}
        elif tool == "prepare_repeat":
            reply = await respond_to_payment(*args, from_tool=True)
        elif tool == "forecast_balance":
            reply = await respond_to_forecast(*args, from_tool=True)
        elif tool == "explain_result":
            reply = {"text": explain(sessionId)}
    if reply is not None:
        async def bank_events():
            yield f"data: {python_json.dumps(reply, ensure_ascii=False)}\n\n"
            yield 'data: {"end": true}\n\n'
        return StreamingResponse(bank_events(), media_type="text/event-stream")

    # data = await prompt.json()
    user_input = prompt # data.get("message", "")
    memory.add("user", user_input)
    
    # Используем payment_data для хранения накопленных данных (не перезаписывается clarification)
    current_data = memory.get_payment_data()
    
    # Извлекаем данные из ввода пользователя и обновляем накопленные данные
    updated_data = extract_data_from_user_input(user_input, current_data)
    
    # Сохраняем накопленные данные платежа
    memory.save_payment_data(updated_data)
    # Также сохраняем как json_state для prompt_builder
    memory.save_json_state(updated_data)

    # формируем промпт системный + память + few_shot
    if LLM_PROVIDER == "lmstudio":
        from app.lmstudio_prompt import build_prompt
        full_prompt = build_prompt(updated_data)
    else:
        full_prompt = prompt_builder(memory)
    # memory.add("user", prompt)

    # Генератор SSE: посимвольно отправляем текст
    # Генерация текста через pipeline (streaming вручную через токены)
    output_text = ""
    json_found = False
    json_response = None
    should_stop = False  # Флаг для остановки генерации

    async def event_generator():
        nonlocal output_text, json_found, json_response, should_stop
        json_check_counter = 0
        model_stream = stream_model(full_prompt, user_input)

        while not should_stop:
            try:
                token = await anext(model_stream)
            except StopAsyncIteration:
                break
            except (httpx.HTTPError, ValueError):
                message = "Упс! похоже сейчас у нас технические проблемы, попробуйте отправить запрос позже"
                yield f"data: {python_json.dumps({'text': message}, ensure_ascii=False)}\n\n"
                break

            if token:
                output_text += token
                yield f"data: {python_json.dumps({'text': token})}\n\n"

                # Проверяем JSON чаще - после каждого токена, если уже есть открывающая скобка
                # Это позволяет остановиться сразу после закрытия JSON
                if not json_found and "{" in output_text:
                    json_check_counter += 1
                    # Проверяем каждые 5 токенов или если есть закрывающая скобка
                    if "}" in output_text or json_check_counter % 5 == 0:
                        try:
                            # Пытаемся найти JSON в output_text
                            json_start = output_text.find('{')
                            json_end = output_text.rfind('}') + 1
                            
                            if json_end > json_start:  # Убеждаемся, что JSON полный
                                json_str = output_text[json_start:json_end]
                                parsed_json, error = validate_and_update_memory(json_str, memory)

                                if error == "invalid_payment_amount":
                                    message = "Укажите положительную сумму перевода с точностью до копеек."
                                    output_text = message
                                    remember_reason(sessionId, "Сумма перевода не прошла проверку. Банковская операция не запускалась.")
                                    should_stop = True
                                    yield f"data: {python_json.dumps({'text': message, 'replaceText': True}, ensure_ascii=False)}\n\n"
                                    break

                                # Если модель вернула JSON с пустыми обязательными полями
                                if error and error.startswith("missing_required_fields:"):
                                    missing_field = error.split(":")[1]
                                    # Генерируем вопрос сами
                                    questions = {
                                        "account": "Подскажите, какой источник оплаты?",
                                        "amount": "Укажите, пожалуйста, сумму",
                                        "currency": "Укажите, пожалуйста, валюту",
                                        "recipient": "Укажите, пожалуйста, получателя"
                                    }
                                    clarification = {
                                        "status": "clarification_required",
                                        "missing_field": missing_field,
                                        "question": questions.get(missing_field, f"Укажите {missing_field}")
                                    }
                                    json_found = True
                                    json_response = clarification
                                    memory.add("agent", python_json.dumps(clarification, ensure_ascii=False))
                                    should_stop = True
                                    response_data = {**clarification, 'json_complete': True, 'clarification': True}
                                    yield f"data: {python_json.dumps(response_data, ensure_ascii=False)}\n\n"
                                    break

                                if error:
                                    # Продолжаем генерацию, если JSON невалидный по другой причине
                                    continue

                                # Если получили валидный JSON (любой - и clarification, и финальный)
                                if parsed_json:
                                    json_found = True
                                    json_response = parsed_json
                                    
                                    # Сохраняем в память
                                    if parsed_json.get("status") == "clarification_required":
                                        # Уточнение — НЕ перезаписываем JSON-стейт с данными платежа!
                                        # Только добавляем clarification в историю диалога
                                        memory.add("agent", python_json.dumps(parsed_json, ensure_ascii=False))
                                        # ОСТАНАВЛИВАЕМ генерацию сразу после clarification
                                        should_stop = True
                                        # Отправляем JSON вместе с флагом завершения
                                        response_data = {**parsed_json, 'json_complete': True, 'clarification': True}
                                        yield f"data: {python_json.dumps(response_data, ensure_ascii=False)}\n\n"
                                        break
                                    else:
                                        # Финальный JSON — исправляем данными из payment_data перед сохранением
                                        # Это гарантирует, что в chat_history будут правильные данные
                                        payment_data = memory.get_payment_data()
                                        if payment_data and payment_data.get("parameters"):
                                            # Объединяем: приоритет у данных из payment_data (они извлечены из текста)
                                            for key, value in payment_data["parameters"].items():
                                                if value is not None and value != "":
                                                    # Если в payment_data есть значение, используем его
                                                    parsed_json["parameters"][key] = value
                                        
                                        # Сохраняем исправленный JSON
                                        memory.save_json_state(parsed_json)
                                        # В chat_history сохраняем ИСПРАВЛЕННЫЙ JSON, чтобы модель видела правильные данные
                                        memory.add("agent", python_json.dumps(parsed_json, ensure_ascii=False))
                                        # ОСТАНАВЛИВАЕМ генерацию после финального JSON
                                        should_stop = True
                                        # Отправляем JSON вместе с флагом завершения
                                        response_data = {**parsed_json, 'json_complete': True}
                                        yield f"data: {python_json.dumps(response_data, ensure_ascii=False)}\n\n"
                                        break
                        except Exception as e:
                            # Продолжаем генерацию при ошибке парсинга
                            pass
                            
        await model_stream.aclose()

        # После завершения потока - финализируем
        if not json_found:
            # Если JSON не найден, сохраняем весь текст
            memory.add("agent", output_text)

        # Всегда отправляем сигнал о завершении генерации
        yield f"data: {python_json.dumps({'end': True})}\n\n"

    # memory.add("agent", output_text)
    # memory.add("system", SYSTEM_PROMPT)
    # log_interaction(user_id="test_user", prompt=prompt, response=output_text)
    return StreamingResponse(event_generator(), media_type="text/event-stream")

@app.get("/")
def root():
    return {"status": "ok", "message": "Backend is running"}

@app.get("/api/chat/reset")
async def reset():
    memory.clear()
    return {"status": "ok"}


class FeedbackRequest(BaseModel):
    user_id: str
    message: str
    comment: str
    feedback: str # "good", "bad", или текстовое описание ошибки

@app.post("/api/feedback")
def collect_feedback(request: FeedbackRequest):
    """
    Ручная обратная связь от пользователя:
    {
    "message_id": "<идентификатор>",
    "feedback": "positive" | "negative",
    "comment": "опциональный текст"
    }
    """
    # data = await request.json()
    # message_id = data.get("message_id")
    # feedback = data.get("feedback")
    # comment = data.get("comment")
    # os.makedirs("data", exist_ok=True)
    # with open("data/feedback_log.jsonl", "a", encoding="utf-8") as f:
    #     f.write(python_json.dumps(feedback.dict(), ensure_ascii=False) + "\n")
    #     return {"status": "ok", "message": "Feedback saved"}

    
    # if not message_id or feedback not in ("positive", "negative"): 
    #     return JSONResponse({"status": "error", "detail": "Некорректный формат данных"}, status_code=400) 
    
    # # Добавляем фидбек в память 
    # feedback_entry = { "type": "feedback", "message_id": message_id, "feedback": feedback, "comment": comment } 
    # memory.add("user_feedback", python_json.dumps(feedback_entry, ensure_ascii=False)) 
    # return {"status": "ok", "message": feedback_entry}
