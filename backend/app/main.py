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
from transformers import AutoTokenizer, AutoModelForCausalLM, TextIteratorStreamer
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
import threading
import os
import asyncio
import torch


app = FastAPI(title="Qwen2.5-7B CPU Backend")
memory = AgentMemory()

# Разрешаем доступ с фронтенда
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # можно ограничить фронтенд
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# MODEL_PATH = "../../ollama/models/Qwen2.5-7B-Instruct-AWQ"
# MODEL_PATH = os.path.abspath("ollama/models/Qwen2.5-7B")
MODEL_PATH = os.path.join(os.path.dirname(__file__), "../../ollama/models/Qwen2.5-7B")
# MODEL_PATH = os.path.join(os.path.dirname(__file__), "../../ollama/models/Qwen2.5-1.5B-Instruct")
MODEL_PATH = os.path.abspath(MODEL_PATH)
MAX_NEW_TOKENS = 512
TEMPERATURE = 0.2
TOP_P = 0.95
TOP_K = 40

# === Проверяем наличие модели ===
if not os.path.exists(MODEL_PATH):
    raise FileNotFoundError(
        f"\nМодель не найдена по пути: {MODEL_PATH}\n"
        f"Проверь, что модель скачана из HuggingFace и лежит в этой папке.\n"
        f"Например: {MODEL_PATH}/config.json, {MODEL_PATH}/tokenizer.json, {MODEL_PATH}/model.safetensors\n"
    )

print(f"Модель найдена: {MODEL_PATH}")

print("Loading tokenizer...")
tokenizer = AutoTokenizer.from_pretrained(
    MODEL_PATH,
    local_files_only=True,   # критично для локальной папки
    trust_remote_code=True    # если модель требует кастомный код
)

print("Loading model on CPU...")
model = AutoModelForCausalLM.from_pretrained(
    MODEL_PATH,
    # device_map="cpu",
    torch_dtype=torch.float32,
    local_files_only=True,
    trust_remote_code=True
)

print("Model loaded successfully!")

# agent = Agent(model, tokenizer)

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
    
    # Извлекаем сумму - ищем любое число в тексте
    # Ищем число, которое может быть связано с валютой, но извлекаем их раздельно
    # Паттерн: число (может быть с десятичной частью), возможно пробел, возможно валюта
    amount_match = re.search(r'(\d+(?:[.,]\d+)?)', user_lower)
    if amount_match:
        amount_str = amount_match.group(1).replace(',', '.')
        try:
            params["amount"] = float(amount_str) if '.' in amount_str else int(amount_str)
        except ValueError:
            pass  # Если не удалось преобразовать, оставляем как есть
    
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
    
    # Простые числовые ответы (сумма)
    if re.match(r'^\d+(?:[.,]\d+)?$', user_stripped):
        amount_str = user_stripped.replace(',', '.')
        params["amount"] = float(amount_str) if '.' in amount_str else int(amount_str)
    
    result["parameters"] = params
    return result


@app.get("/api/chat/stream")
async def stream_chat(prompt: str):
    # data = await prompt.json()
    user_input = prompt # data.get("message", "")
    memory.add("user", user_input)
    
    # Используем payment_data для хранения накопленных данных (не перезаписывается clarification)
    current_data = memory.get_payment_data()
    
    print(f"User input: {user_input}")
    print(f"Payment data before: {current_data}")
    
    # Извлекаем данные из ввода пользователя и обновляем накопленные данные
    updated_data = extract_data_from_user_input(user_input, current_data)
    
    print(f"Extracted data: account={updated_data.get('parameters', {}).get('account')}, "
          f"amount={updated_data.get('parameters', {}).get('amount')}, "
          f"currency={updated_data.get('parameters', {}).get('currency')}, "
          f"recipient={updated_data.get('parameters', {}).get('recipient')}")
    
    # Сохраняем накопленные данные платежа
    memory.save_payment_data(updated_data)
    # Также сохраняем как json_state для prompt_builder
    memory.save_json_state(updated_data)
    
    print(f"Payment data after: {updated_data}")
    
    # Проверяем, что данные действительно сохранились
    saved_data = memory.get_payment_data()
    print(f"Verified saved data: account={saved_data.get('parameters', {}).get('account') if saved_data else None}")

    # формируем промпт системный + память + few_shot
    full_prompt = prompt_builder(memory)
    # memory.add("user", prompt)

    inputs = tokenizer(full_prompt, return_tensors="pt").to(model.device)
    streamer = TextIteratorStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True)

    generation_kwargs = dict(
        **inputs,
        streamer=streamer,
        max_new_tokens=MAX_NEW_TOKENS,          # Увеличил для гарантии полного JSON
        temperature=TEMPERATURE,                # СНИЖЕНО для детерминированности
        top_p=TOP_P,                            # Добавлен nucleus sampling
        top_k=TOP_K,                            # Ограничиваем словарь
        do_sample=True,                         # Разрешаем сэмплирование (нужно для top_p/top_k)
        repetition_penalty=1.1,                 # Штраф за повторения
        pad_token_id=tokenizer.eos_token_id,    # Важно для избежания ошибок
        eos_token_id=tokenizer.eos_token_id,    # Критически важно
        num_return_sequences=1                  # Только одна последовательность
    )

    thread = threading.Thread(target=model.generate, kwargs=generation_kwargs)
    thread.start()

    # Генератор SSE: посимвольно отправляем текст
    # Генерация текста через pipeline (streaming вручную через токены)
    output_text = ""
    json_found = False
    json_response = None
    should_stop = False  # Флаг для остановки генерации

    async def event_generator():
        nonlocal output_text, json_found, json_response, should_stop
        timeout_counter = 0
        json_check_counter = 0  # Счетчик для проверки JSON

        # Читаем токены пока streamer активен и не нужно остановиться
        while (thread.is_alive() or not streamer.queue.empty()) and not should_stop:
            if timeout_counter > 120:  # failsafe — 120 итераций без данных
                yield f"data: {python_json.dumps({'error': 'timeout'})}\n\n"
                should_stop = True
                break

            token = None
            try:
                token = next(streamer)
            except StopIteration:
                break
            except Exception:
                await asyncio.sleep(0.05)
                timeout_counter += 1
                continue

            if token:
                timeout_counter = 0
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
                            
            await asyncio.sleep(0)
        
        # Если мы остановились из-за найденного JSON, ждем завершения потока
        if should_stop:
            # Даем потоку немного времени на завершение (но не ждем слишком долго)
            thread.join(timeout=1)
        else:
            # Если не остановились, ждем нормального завершения
            thread.join(timeout=5)
        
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
