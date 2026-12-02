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
from fastapi.responses import JSONResponse, StreamingResponse
import httpx
import logging
import re
from urllib.parse import urlsplit
from uuid import UUID
from app.agent.bank_tools import ToolSelectionError, choose_bank_tool
from app.agent.transfer_intake import respond_to_transfer
from app.bank_context import audit, explain, initialize as initialize_bank_context, remember_reason, start_turn
from app.bank_directory import CLIENT_ID, SOURCE_ISSUE_COUNT, respond_to_accounts
from app.bank_directory import router as bank_directory_router
from app.bank_forecast import respond_to_forecast
from app.bank_history import HISTORY_SUBJECT, SEARCH_ACTION, respond_to_search, router as bank_history_router
from app.bank_payment import respond_to_new_payment, respond_to_payment, router as bank_payment_router
from app.bank_scenarios import respond_to_compound
from app.payment_store import initialize as initialize_payment_store
from app.voice import router as voice_router
# from backend.app.model__back import generate_response
from app.agent.memory import AgentMemory
from pydantic import BaseModel
# from app.agent.core_agent import Agent
# from app.services.validate_and_update_memory import validate_json_response
import json as python_json
import os


app = FastAPI(title="VADAROD AI Backend")
app.include_router(voice_router)
app.include_router(bank_directory_router)
app.include_router(bank_history_router)
app.include_router(bank_payment_router)
initialize_payment_store()
initialize_bank_context()


class QueryStringFilter(logging.Filter):
    def filter(self, record):
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, status = record.args
            record.args = (client, method, path.partition("?")[0], version, status)
        return True


logging.getLogger("uvicorn.access").addFilter(QueryStringFilter())

# Разрешаем доступ с фронтенда
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("WEB_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:3000,http://localhost:3000").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
ollama_address = urlsplit(OLLAMA_URL)
if (ollama_address.scheme not in {"http", "https"}
        or ollama_address.hostname not in {"127.0.0.1", "::1", "localhost", "ollama", "host.docker.internal"}
        or ollama_address.username or ollama_address.path or ollama_address.query or ollama_address.fragment):
    raise RuntimeError("OLLAMA_URL must point to the local Ollama service")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "vadarod-qwen:4b")


CLARIFICATION = "Уточните, что нужно сделать: найти платёж, посмотреть баланс, подготовить оплату или рассчитать прогноз?"
UNSUPPORTED = "Такое действие в демо недоступно. Могу показать баланс, найти платёж, подготовить оплату или рассчитать прогноз."
TRANSFER_HELP = (
    "Откройте раздел «Переводы» в приложении своего банка. "
    "Выберите получателя по телефону или реквизитам, проверьте его имя и сумму, затем подтвердите в банке. "
    "Если хотите подготовить оплату бизнес-контрагенту в этом чате, укажите получателя и сумму."
)


@app.get("/api/chat/stream")
async def stream_chat(prompt: str, request: Request, sessionId: UUID | None = None, demoFailure: bool = False):
    if not start_turn(sessionId, independent=bool(SEARCH_ACTION.match(prompt.casefold()))):
        return JSONResponse({"text": "Сессия принадлежит другому демо-клиенту. Откройте новый чат."}, status_code=403)
    audit("agent.turn")
    args = (prompt, request, sessionId, demoFailure)
    reply = None
    if re.match(r"\s*(?:почему(?:\s+ты)?(?:\s+так)?(?:\s+решил[а]?)?|объясни(?:те)?\s+(?:результат|решение))[.!?\s]*$",
                prompt, re.IGNORECASE):
        reply = {"text": explain(sessionId)}
        audit("agent.intent", intent="explain_result")
    if reply is None:
        reply = await respond_to_compound(*args)
    if reply is None:
        reply = await respond_to_forecast(*args)
        if reply is not None:
            audit("agent.intent", intent="forecast_balance")
    if reply is None:
        reply = await respond_to_payment(*args)
        if reply is not None:
            audit("agent.intent", intent="prepare_repeat")
    if reply is None:
        search_reply = await respond_to_search(*args)
        if search_reply is not None:
            reply = {"text": search_reply}
            audit("agent.intent", intent="search_history")
    if reply is None:
        reply = await respond_to_new_payment(prompt, request, sessionId)
        if reply is not None:
            audit("agent.intent", intent="prepare_new_payment")
    if reply is None:
        reply = respond_to_transfer(prompt, sessionId)
    if reply is None and re.search(r"\b(?:отправь|подпиши|подтверди|исполняй|отправляй)\w*\b.*\b(?:плат[её]ж|перевод|документ)\w*\b", prompt, re.I):
        reply = {"text": "Отправка доступна после согласия на карточке конкретного платежа. Подготовьте превью и проверьте реквизиты."}
        remember_reason(sessionId, "Текстовая команда не заменяет подтверждение на карточке. Банковская запись не запускалась.")
        audit("payment.text_confirmation.rejected", errorCode="CARD_CONFIRMATION_REQUIRED")
    if reply is None:
        try:
            decision = await choose_bank_tool(OLLAMA_URL, OLLAMA_MODEL, prompt)
        except ToolSelectionError as error:
            audit("agent.model.error", errorCode=str(error))
            remember_reason(sessionId, "Локальная модель не определила намерение. Банковская запись не запускалась.")
            reply = {"text": "Не удалось распознать команду через локальную модель. " + CLARIFICATION}
        else:
            intent = decision.intent
            audit("agent.intent", intent=intent)
            if intent in {"search_history", "prepare_repeat", "prepare_new_payment", "forecast_balance",
                          "current_balance", "forecast_followup", "check_repeat", "list_accounts", "explain_result"}:
                audit("agent.bank_tool", toolName=intent)
            if intent == "search_history":
                result = await respond_to_search(*args, from_tool=True)
                reply = {"text": result} if result else None
            elif intent == "prepare_repeat":
                reply = await respond_to_payment(*args, from_tool=True)
            elif intent == "prepare_new_payment":
                reply = await respond_to_new_payment(prompt, request, sessionId, from_tool=True)
            elif intent in {"forecast_balance", "current_balance", "forecast_followup", "check_repeat"}:
                reply = await respond_to_forecast(
                    *args, from_tool=True, current_balance=intent == "current_balance",
                    operations=decision.operations if intent in {"forecast_balance", "forecast_followup"} else None,
                    extend_previous=intent == "forecast_followup",
                    check_repeat=intent == "check_repeat",
                )
            elif intent == "list_accounts":
                reply = await respond_to_accounts(request, sessionId)
            elif intent == "explain_result":
                subject = decision.explanation_subject
                query = prompt.casefold()
                if (re.search(r"\b(?:сумм|цифр|числ)\w*\b", query) and not HISTORY_SUBJECT.search(query)
                        and not re.search(r"\b(?:баланс|остаток|прогноз|дефицит)\w*\b", query)):
                    subject = "amount"
                reply = {"text": explain(sessionId, subject)}
            elif intent == "transfer_intake":
                reply = respond_to_transfer(prompt, sessionId, from_intent=True,
                                            amount_text=decision.transfer_amount,
                                            recipient_text=decision.transfer_recipient)
            elif intent == "transfer_help":
                reply = {"text": TRANSFER_HELP}
            elif intent == "general_question":
                reply = {"text": (decision.answer or "").strip() or UNSUPPORTED}
            elif intent == "unsupported":
                reply = {"text": UNSUPPORTED}
    if reply is None:
        remember_reason(sessionId, "Намерение осталось неоднозначным. Банковские операции не запускались.")
        reply = {"text": CLARIFICATION}
        audit("agent.clarification", errorCode="BANK_INTENT_UNKNOWN")

    audit("agent.turn.completed", status="answered")

    async def bank_events():
        yield f"data: {python_json.dumps(reply, ensure_ascii=False)}\n\n"
        yield 'data: {"end": true}\n\n'

    return StreamingResponse(bank_events(), media_type="text/event-stream")


@app.get("/")
def root():
    return {"status": "ok", "message": "Backend is running"}


@app.get("/health")
async def health():
    try:
        async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
            response = await client.get(f"{OLLAMA_URL}/api/tags")
            response.raise_for_status()
        models = {item.get("name") for item in response.json()["models"]}
        if OLLAMA_MODEL not in models:
            return JSONResponse({"status": "unavailable", "reason": "model_not_registered"}, status_code=503)
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        return JSONResponse({"status": "unavailable", "reason": "ollama_unreachable"}, status_code=503)
    return {"status": "ok", "model": OLLAMA_MODEL, "demoClientId": CLIENT_ID, "sourceIssues": SOURCE_ISSUE_COUNT}


@app.get("/api/chat/reset")
async def reset(sessionId: UUID):
    if not start_turn(sessionId):
        return JSONResponse({"text": "Сессия принадлежит другому демо-клиенту."}, status_code=403)
    memory = AgentMemory(session_id=sessionId)
    try:
        memory.clear()
    finally:
        memory.close()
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
