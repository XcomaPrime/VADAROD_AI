# ai-stream — документация для передачи проекта

> Репозиторий: `git@gitlab.byvmz.online:ai/ai-stream.git`  
> Назначение: прототип **банковского AI-ассистента** для сценариев платежей и банковских операций с потоковой генерацией ответов и структурированным JSON на выходе.

---

## 1. Общее описание

**ai-stream** — full-stack приложение для диалога с LLM в контексте банковских операций (переводы, платежи, выписки, открытие продуктов). Пользователь пишет запрос на естественном языке; ассистент:

1. Извлекает параметры операции из текста (regex + LLM).
2. Накапливает их в памяти между репликами.
3. Задаёт уточняющие вопросы, если данных не хватает.
4. Возвращает **строго JSON** — либо `clarification_required`, либо финальный intent с параметрами.

Стек:

| Слой | Технологии |
|------|------------|
| Frontend | React 19, TypeScript, Vite, Ant Design |
| Backend | FastAPI, Uvicorn, PyTorch, HuggingFace Transformers |
| Память | SQLite (`data/memory.db`) |
| LLM (текущий) | Qwen2.5-7B-Instruct, локальная загрузка через Transformers (CPU) |

---

## 2. Архитектура

```
┌─────────────┐   SSE (EventSource)    ┌──────────────────────────────────┐
│  Frontend   │ ──────────────────────►│  FastAPI Backend (port 8000)      │
│  ChatStream │  GET /api/chat/stream  │                                   │
└─────────────┘                        │  1. extract_data_from_user_input  │
                                       │  2. AgentMemory (SQLite)           │
                                       │  3. prompt_builder()               │
                                       │  4. LLM generate (stream tokens)   │
                                       │  5. validate_and_update_memory()   │
                                       └──────────────┬───────────────────┘
                                                      │
                                                      ▼
                                       ┌──────────────────────────────────┐
                                       │  Qwen2.5-7B (локально)            │
                                       │  ollama/models/Qwen2.5-7B/        │
                                       └──────────────────────────────────┘
```

**Поток одного сообщения:**

1. Пользователь отправляет текст → frontend открывает SSE на `/api/chat/stream?prompt=...`.
2. Backend сохраняет сообщение в `chat_history`, извлекает сущности regex-ом, обновляет `payment_data`.
3. `prompt_builder()` собирает system prompt + few-shot примеры + историю + `current_json`.
4. Модель генерирует токены; backend стримит их клиенту и параллельно ищет валидный JSON.
5. При обнаружении JSON — валидация, обновление памяти, отправка `{json_complete: true}`, остановка генерации.
6. Frontend рендерит либо карточку уточнения, либо дерево финального JSON.

---

## 3. Структура репозитория

```
ai-stream/
├── backend/
│   ├── app/
│   │   ├── main.py                    # FastAPI, SSE, загрузка модели, extract_data
│   │   ├── llm.py                     # Адаптер async_generate (не используется в main)
│   │   ├── logger.py                  # Логирование диалогов в JSONL
│   │   ├── agent/
│   │   │   ├── memory.py              # SQLite-память агента
│   │   │   └── prompt_builder.py      # SYSTEM_PROMPT, DIALOG_EXAMPLES, сборка промпта
│   │   ├── services/
│   │   │   ├── validate_and_update_memory.py  # Парсинг/валидация JSON ответа
│   │   │   └── validate_and_ask.py    # Устаревшая версия (другая схема JSON)
│   │   └── data/
│   │       └── payment_agent.jsonl    # Датасет для fine-tune
│   ├── models/                        # Скрипты LoRA fine-tune
│   │   ├── finetune_qwen.py
│   │   ├── peft_adapter.py
│   │   └── incremental_learning.py
│   ├── requirements.txt
│   └── Dockerfile
├── frontend/
│   ├── src/
│   │   ├── ChatStream.tsx             # Основной UI чата + SSE + голосовой ввод
│   │   ├── RenderAgentJson.tsx        # Рендер JSON/clarification
│   │   ├── ClarificationButton.tsx    # Кнопки быстрого ответа
│   │   ├── VoiceOver.ts               # Озвучка вопросов (Web Speech API)
│   │   └── services/qwen-api.ts       # Устаревший POST /api/chat (не используется)
│   └── vite.config.ts                 # Proxy /api → :8000
├── ollama/models/Qwen2.5-7B/          # Локальная модель (не в git, скачивается отдельно)
├── data/                              # SQLite БД, логи (runtime)
├── docker-compose.yml                 # ollama + backend + frontend
├── start_frontend_backend_ollama.txt  # Заметки по запуску
└── docs/HANDOVER.md                   # Этот файл
```

---

## 4. Запуск

### 4.1. Требования

- Python 3.11+
- Node.js 18+
- ~16 GB RAM для Qwen2.5-7B на CPU (медленно; GPU предпочтительнее)
- Модель в `ollama/models/Qwen2.5-7B/` (скачать через HuggingFace)

### 4.2. Backend

```bash
cd backend
python -m venv venv
venv\Scripts\activate          # Windows
# source venv/bin/activate     # Linux/Mac

pip install -r requirements.txt
cd app
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

> **Важно:** запускать из каталога `backend/app`, т.к. импорты вида `from app.agent.memory import ...` и путь к модели относительны.

Проверка: `GET http://127.0.0.1:8000/` → `{"status": "ok"}`.

### 4.3. Frontend

```bash
cd frontend
npm install
npm run dev
```

Открыть URL из вывода Vite (обычно `http://localhost:5173`).

### 4.4. Docker (опционально)

```bash
docker compose up -d
```

- Ollama: `:11434`
- Backend: `:8000`
- Frontend: `:3000`

> Текущий `main.py` **не использует Ollama API** — модель грузится напрямую через Transformers. Docker-compose для Ollama — задел на будущее.

---

## 5. API Backend

| Метод | Путь | Описание |
|-------|------|----------|
| `GET` | `/` | Health check |
| `GET` | `/api/chat/stream?prompt={text}` | SSE-стрим ответа агента |
| `GET` | `/api/chat/reset` | Очистка всей памяти агента |
| `POST` | `/api/feedback` | Сбор обратной связи (заготовка, логирование закомментировано) |

### 5.1. SSE `/api/chat/stream`

**Запрос:** `GET /api/chat/stream?prompt=переведи%20100%20рублей%20маме`

**События (формат `data: {...}\n\n`):**

| Поле | Значение |
|------|----------|
| `{"text": "..."}` | Очередной токен текста (до распознавания JSON) |
| `{"status": "clarification_required", "missing_field": "...", "question": "...", "json_complete": true}` | Нужно уточнение |
| `{"intent": "...", "action": "...", "parameters": {...}, "json_complete": true}` | Финальный JSON |
| `{"end": true}` | Конец генерации |
| `{"error": "timeout"}` | Таймаут (120 итераций без токенов) |

### 5.2. Сброс сессии

```bash
curl http://127.0.0.1:8000/api/chat/reset
```

---

## 6. Память агента (`AgentMemory`)

Файл: `backend/app/agent/memory.py`  
БД: `data/memory.db` (путь задаётся через env `DATA_DIR`, по умолчанию `data/`).

### 6.1. Таблицы SQLite

| Таблица | Назначение |
|---------|------------|
| `chat_history` | История диалога: `role` (user/agent/system), `content`, `timestamp`. Лимит 200 записей. |
| `agent_state` | Последний JSON-стейт агента (`json_state`). Одна строка (`id=1`). |
| `payment_data` | **Накопленные данные платежа** — не перезаписываются clarification-ответами. Ключевой источник для `current_json` в промпте. |

### 6.2. Ключевые методы

```python
memory.add(role, content)           # Добавить сообщение в историю
memory.get_context(limit=10)        # Последние N сообщений для промпта
memory.save_payment_data(dict)      # Сохранить накопленные параметры платежа
memory.get_payment_data()           # Получить накопленные параметры
memory.save_json_state(dict)        # Сохранить JSON-стейт
memory.get_last_json()              # Получить JSON-стейт
memory.clear()                      # Полная очистка (история + стейты)
```

### 6.3. Двухуровневое хранение JSON

Это **важная архитектурная деталь**:

- **`payment_data`** — «источник правды» для заполненных полей (account, amount, currency, recipient). Обновляется regex-извлечением из текста пользователя **до** вызова LLM. Не затирается clarification-ответами модели.
- **`agent_state` / `json_state`** — последний JSON от модели; может содержать clarification.
- **`chat_history`** — полный диалог; в него пишутся и уточняющие вопросы, и финальные JSON (после merge с `payment_data`).

При финальном JSON backend **мерджит** `payment_data` в ответ модели, чтобы исправить «галлюцинации» (когда модель подставляет значения, которых пользователь не называл).

---

## 7. Промпты

Файл: `backend/app/agent/prompt_builder.py`

### 7.1. Структура промпта

```
SYSTEM_PROMPT          — роль, формат JSON, правила, алгоритм
DIALOG_EXAMPLES        — few-shot примеры (~30 диалогов)
{role}: {content}      — последние 10 сообщений из chat_history
[current_json]         — payment_data (или пустой шаблон)
[task]                 — пошаговая инструкция для текущего шага
[user input]           — маркер конца (модель продолжает генерацию)
```

### 7.2. Форматы ответа модели

**Финальный JSON** (все обязательные поля заполнены):

```json
{
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": "зарплатная карта",
    "amount": 1000,
    "currency": 840,
    "recipient": "маме",
    "period": null,
    "extra": null
  }
}
```

**Уточнение** (не хватает данных):

```json
{
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты?"
}
```

**Отмена:**

```json
{"status": "cancelled"}
```

### 7.3. Обязательные поля для платежей

Для `intent` ∈ {`платеж`, `перевод`, `платёж`} обязательны:

- `account` — источник средств (карта, счёт)
- `amount` — сумма (число)
- `currency` — код ISO 4217 (число: 933=BYN, 840=USD, 643=RUB, 978=EUR, …)
- `recipient` — получатель

### 7.4. Правила редактирования промптов

1. **Не сокращать** `SYSTEM_PROMPT` без тестирования — модель склонна «додумывать» значения.
2. Few-shot примеры должны демонстрировать **последовательные уточнения** (по одному полю).
3. После изменения промпта — прогнать сценарии: «сделай перевод» → «зарплатная карта» → «1000» → «USD» → «маме».
4. Regex в `main.py` (`extract_data_from_user_input`) и промпт должны быть **согласованы** по названиям полей.
5. Параметры генерации в `main.py`: `TEMPERATURE=0.2`, `MAX_NEW_TOKENS=512` — низкая температура для стабильного JSON.

---

## 8. Извлечение данных из текста (regex)

Функция `extract_data_from_user_input()` в `main.py` работает **до** LLM:

- Intent/action по ключевым словам (перевод, оплата, баланс, выписка, …)
- Сумма — первое число в тексте
- Account — «зарплатная карта», «основной счёт», regex по «… карте/счёте»
- Recipient — родственники (мама, папа, жена, …)
- Currency — только через `simple_answers` для коротких ответов («USD», «бел руб»)

> Валюта из полного предложения **намеренно не извлекается regex-ом** — это задача LLM по контексту («100 бел руб»).

---

## 9. Валидация JSON

Файл: `backend/app/services/validate_and_update_memory.py`

- Рекурсивный regex для поиска JSON в потоке токенов.
- Проверка структуры: `intent`, `action`, `entity`, `parameters`.
- Для платежей — проверка обязательных полей; при пустых полях возвращается `missing_required_fields:{field}` → backend сам генерирует clarification.
- Ошибки пишутся в `logs/invalid_json.log`.
- `regenerate_response_if_invalid()` — перегенерация при невалидном JSON (до 2 retry; в текущем main не вызывается активно).

---

## 10. Frontend

### 10.1. Основной компонент — `ChatStream.tsx`

- SSE через `EventSource` на `http://127.0.0.1:8000/api/chat/stream?prompt=...`
- Голосовой ввод (Web Speech API, `ru-RU`)
- Озвучка уточняющих вопросов (`VoiceOver.ts`)
- Кнопки быстрого ответа для полей account/currency (`ClarificationButton.tsx`)

### 10.2. Конфигурация

- Vite proxy: `/api` → `http://127.0.0.1:8000` (но ChatStream ходит напрямую на `:8000`, не через proxy).
- CSP в dev: `connect-src 'self' http://127.0.0.1:8000`.

### 10.3. Известные ограничения

- URL backend захардкожен (`127.0.0.1:8000`) — для деплоя вынести в env (`VITE_API_URL`).
- `qwen-api.ts` и `ChatAgent.tsx` — старые заготовки, не используются.
- Файлы `ChatStream copy.tsx`, `vite.config copy.ts` — черновики, можно удалить.

---

## 11. Fine-tuning и датасеты

Скрипты в `backend/models/`:

| Файл | Назначение |
|------|------------|
| `finetune_qwen.py` | LoRA fine-tune Qwen2.5-7B на `payment_agent.jsonl` |
| `peft_adapter.py` | Работа с PEFT-адаптером |
| `incremental_learning.py` | Инкрементальное дообучение |
| `testing_finetuned_model.py` | Тест fine-tuned модели |

Датасет `backend/app/data/payment_agent.jsonl` — пары instruction/output (старый формат полей: amount, currency, title, source). **Не совпадает** с текущей схемой JSON в промпте — при дообучении нужна миграция формата.

Запуск fine-tune (из `start_frontend_backend_ollama.txt`):

```bash
python -m venv qwen_finetune_env && qwen_finetune_env\Scripts\activate
pip install torch accelerate transformers peft datasets safetensors
python backend/models/finetune_qwen.py
```

---

## 12. Правила использования и разработки

### 12.1. Для разработчиков

1. **Не менять схему JSON** без синхронного обновления: промпт, валидация, frontend (`RenderAgentJson`), regex-извлечение.
2. **Тестировать многошаговые диалоги** — основная ценность в накоплении `payment_data` между репликами.
3. **Не повышать temperature** без необходимости — JSON становится нестабильным.
4. **Логи:** смотреть консоль backend (print с 🔍) и `logs/invalid_json.log`.
5. **Память:** `/api/chat/reset` между тест-сессиями.
6. **Модель:** путь `MODEL_PATH` в `main.py` — единственная точка конфигурации LLM (сейчас `ollama/models/Qwen2.5-7B`).

### 12.2. Для интеграции с банковским приложением

Финальный JSON — контракт для downstream-системы:

```json
{
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": "зарплатная карта",
    "amount": 1000,
    "currency": 840,
    "recipient": "маме"
  }
}
```

Интегратор должен:
- Слушать SSE-событие с `json_complete: true` и `intent` (без `status`).
- Обрабатывать `clarification_required` — показать `question` пользователю.
- Вызывать `/api/chat/reset` при смене сценария/пользователя.

---

## 13. Переподключение на локальный Qwen3-сервер

### 13.1. Целевой сервер

```
POST http://192.168.100.131:8000/generate
Content-Type: application/json

{
  "prompt": "...",
  "max_tokens": 512,
  "temperature": 0.7
}
```

> **Перед интеграцией:** уточнить формат **ответа** сервера (поле `text`, `response`, `generated_text` и т.д.) и наличие **streaming**-эндпоинта.

### 13.2. Рекомендуемый план миграции

#### Шаг 1. Создать HTTP-клиент LLM

Файл `backend/app/llm_client.py`:

```python
import os
import httpx

LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://192.168.100.131:8000")
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS", "512"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.2"))

async def generate(prompt: str) -> str:
    async with httpx.AsyncClient(timeout=120.0) as client:
        resp = await client.post(
            f"{LLM_BASE_URL}/generate",
            json={
                "prompt": prompt,
                "max_tokens": LLM_MAX_TOKENS,
                "temperature": LLM_TEMPERATURE,
            },
        )
        resp.raise_for_status()
        data = resp.json()
        # TODO: подставить реальное имя поля из ответа сервера
        return data.get("text") or data.get("response") or data["generated_text"]
```

#### Шаг 2. Убрать загрузку модели из `main.py`

Удалить (или обернуть в `if os.getenv("LLM_MODE") == "local"`):

- `AutoTokenizer.from_pretrained(...)`
- `AutoModelForCausalLM.from_pretrained(...)`
- `TextIteratorStreamer`, `threading.Thread`, `model.generate(...)`

#### Шаг 3. Адаптировать SSE-генератор

```python
from app.llm_client import generate

async def event_generator():
    full_prompt = prompt_builder(memory)
    output_text = await generate(full_prompt)

    # Имитация стриминга для UI (если сервер не поддерживает SSE)
    for ch in output_text:
        yield f"data: {json.dumps({'text': ch})}\n\n"
        await asyncio.sleep(0)

    # Далее — существующая логика validate_and_update_memory(output_text, memory)
    ...
```

#### Шаг 4. Переменные окружения

```env
LLM_BASE_URL=http://192.168.100.131:8000
LLM_MAX_TOKENS=512
LLM_TEMPERATURE=0.2
DATA_DIR=data
```

#### Шаг 5. Зависимости

Для HTTP-режима из `requirements.txt` можно убрать `torch` и `transformers` — backend станет лёгким (~50 MB RAM вместо ~16 GB).

Добавить: `httpx`.

#### Шаг 6. Промпт под Qwen3

- Проверить, нужен ли **chat template** (Qwen3 Instruct ожидает `<|im_start|>system\n...` формат).
- Если сервер принимает только `prompt` — обернуть промпт в chat template в `prompt_builder()` или в `llm_client.generate()`.
- Прогнать тесты JSON-ответов; при необходимости снизить `temperature` до `0.1–0.2`.

#### Шаг 7. Frontend

- Вынести URL API в `VITE_API_URL`.
- При деплое на другой хост обновить CSP в `vite.config.ts`.

### 13.3. Проверка после миграции

```bash
# 1. Прямой тест LLM-сервера
curl http://192.168.100.131:8000/generate \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Объясни квантование простыми словами.", "max_tokens": 150, "temperature": 0.7}'

# 2. Тест backend
curl "http://127.0.0.1:8000/api/chat/stream?prompt=сделай%20перевод"

# 3. Сброс памяти
curl http://127.0.0.1:8000/api/chat/reset
```

---

## 14. Рекомендации по развитию

### Краткосрочные (1–2 недели)

| Задача | Зачем |
|--------|-------|
| HTTP-адаптер для Qwen3 (`llm_client.py`) | Убрать зависимость от локальной модели, ускорить итерации |
| Env-конфиг (`LLM_BASE_URL`, `VITE_API_URL`) | Деплой без правок кода |
| Активировать `/api/feedback` + `logger.py` | Сбор данных для fine-tune |
| Удалить дубликаты (`validate_and_ask.py`, `ChatStream copy.tsx`) | Снизить путаницу |
| Unit-тесты для `validate_and_update_memory` и `extract_data_from_user_input` | Регрессии при правках промпта |

### Среднесрочные (1–2 месяца)

| Задача | Зачем |
|--------|-------|
| Миграция датасета на новую JSON-схему + LoRA fine-tune Qwen3 | Точность банковских сценариев |
| Streaming от Qwen3-сервера (если поддерживается) | UX без имитации посимвольного вывода |
| Session ID / multi-user память | Изоляция диалогов разных пользователей |
| Интеграция с ib_bapb (виджет чата) | Продуктовое использование |
| Rate limiting, auth на API | Безопасность |

### Долгосрочные

- RAG по справочникам банка (тарифы, лимиты, продукты).
- Tool calling: после финального JSON — вызов реальных API банка.
- A/B тестирование промптов и моделей.
- Мониторинг качества (доля valid JSON, доля clarification, feedback score).

Подробное описание ключевых задач — в [разделе 15](#15-детальное-описание-задач-roadmap).

---

## 15. Детальное описание задач roadmap

Ниже — развёрнутое описание приоритетных задач: что не так сейчас, зачем исправлять и как выглядит конечная цель. Конкретную реализацию разработчик выбирает сам.

### 15.1. HTTP-адаптер для Qwen3 (`llm_client.py`)

**Краткосрочная задача**

#### Проблема

В `main.py` при каждом старте backend:

- загружает Qwen2.5-7B через Transformers (~14 GB на диске, ~8–16 GB RAM);
- держит модель в памяти процесса FastAPI;
- генерирует ответ через `model.generate()` + `TextIteratorStreamer` в отдельном потоке.

На CPU один ответ может занимать **30–120 секунд**. Без GPU и без скачанной модели backend **не стартует** (`FileNotFoundError`). При этом уже есть отдельный сервер Qwen3 на `192.168.100.131:8000/generate` — backend его не использует.

Backend совмещает **API-слой** (память, промпты, валидация JSON) и **inference-слой** (PyTorch). Это разные задачи; их связка усложняет передачу проекта и работу с внешней моделью.

#### Почему нужно исправить

| Аспект | Сейчас | После адаптера |
|--------|--------|----------------|
| Запуск backend | Нужна модель + PyTorch | Достаточно HTTP-клиента, ~50 MB RAM |
| Скорость итераций | Перезапуск = перезагрузка модели | Backend стартует за секунды |
| Масштабирование | 1 процесс = 1 модель в RAM | LLM на отдельной машине/GPU |
| Смена модели | Правка кода, скачивание весов | Смена `LLM_BASE_URL` |

#### Конечная цель

- Единый модуль `llm_client.py` с абстракцией «отправить промпт → получить текст».
- `main.py` не зависит от `torch` / `transformers` в runtime-режиме с внешним сервером.
- Переключение между локальной моделью и Qwen3-сервером — через конфигурацию, без правок бизнес-логики.
- Backend поднимается на любой машине, где доступен LLM-сервер.

**Критерии готовности:** backend стартует без каталога `ollama/models/`; типовой многошаговый диалог работает через внешний сервер; время ответа определяется скоростью Qwen3, а не CPU машины разработчика.

**На что обратить внимание:** формат ответа сервера (`text` / `response` / другое поле); поддержка streaming на стороне сервера; возможная необходимость chat template для Qwen3 Instruct.

---

### 15.2. Env-конфиг (`LLM_BASE_URL`, `VITE_API_URL`)

**Краткосрочная задача**

#### Проблема

Адреса и параметры захардкожены в коде:

- Frontend: `http://127.0.0.1:8000` в `ChatStream.tsx`, `ChatStream copy.tsx`, `ChatAgent.tsx`, `qwen-api.ts`.
- Vite: proxy и CSP тоже привязаны к `127.0.0.1:8000`.
- Backend: путь к модели, `TEMPERATURE`, `MAX_NEW_TOKENS` — константы в `main.py`.

Proxy в `vite.config.ts` настроен, но **ChatStream ходит напрямую** на `:8000`, минуя proxy — дублирование и путаница.

#### Почему нужно исправить

- На другой машине или в Docker `127.0.0.1` указывает на localhost клиента, а не на сервер.
- Production-сборка frontend требует пересборки при смене хоста backend.
- CSP блокирует запросы, если API на другом домене/IP.
- Новый разработчик не может подключиться к общему Qwen3-серверу без правок исходников.

#### Конечная цель

- Все URL и параметры LLM — через переменные окружения (`.env`, `.env.example` в репозитории).
- Frontend использует `VITE_API_URL` или относительные пути `/api/...` с proxy в dev.
- Backend читает `LLM_BASE_URL`, `LLM_MAX_TOKENS`, `LLM_TEMPERATURE`, `DATA_DIR` из env.
- Деплой на другой IP/порт — смена конфига, без правок `.tsx` / `.py`.

**Критерии готовности:** один `.env.example` описывает окружение; смена хоста не требует коммита в код.

---

### 15.3. Активировать `/api/feedback` + `logger.py`

**Краткосрочная задача**

#### Проблема

Инфраструктура для сбора данных **написана, но отключена**:

- `collect_feedback()` в `main.py` — весь код закомментирован, endpoint фактически ничего не делает.
- `log_interaction()` импортируется, но вызов в `stream_chat` закомментирован.
- `logger.py` готов писать в `data/conversation_log.jsonl`, но не используется.
- На frontend нет UI для обратной связи (👍/👎).

Каждый диалог исчезает после `/api/chat/reset`, кроме текущей SQLite-сессии. Нет материала для анализа ошибок и обучения.

#### Почему нужно исправить

Сейчас качество агента держится на:

- огромном `SYSTEM_PROMPT` (~570 строк);
- regex в `extract_data_from_user_input`;
- merge `payment_data` для исправления галлюцинаций модели.

Это компенсация слабости модели, а не долгосрочное решение. Без логов невозможно:

- понять, где модель ошибается (какие поля, какие формулировки);
- собрать датасет для fine-tune;
- измерить улучшения после смены промпта или модели.

Fine-tune скрипт (`finetune_qwen.py`) уже есть, но `payment_agent.jsonl` — **7 строк** устаревшего формата. Новые данные нужно брать из реальных диалогов.

#### Конечная цель

Два потока данных:

| Поток | Файл | Содержимое | Когда пишется |
|-------|------|------------|---------------|
| Автолог | `data/conversation_log.jsonl` | prompt, response, timestamp | Каждый ответ агента |
| Feedback | `data/feedback_log.jsonl` | оценка, комментарий, контекст диалога | По действию пользователя |

На frontend — возможность оценить ответ агента. В логах сохранять достаточно контекста для последующей разметки и экспорта в JSONL.

**Критерии готовности:** после периода тестирования в `data/` накапливаются записи; «плохие» ответы можно отфильтровать и использовать для улучшения промпта или fine-tune.

**Замечания по текущему коду:** схема `FeedbackRequest` (`good`/`bad`) не совпадает с docstring (`positive`/`negative`) — нужна унификация; `log_interaction` стоит расширить полями `payment_data`, `parsed_json`.

---

### 15.4. Удалить дубликаты (`validate_and_ask.py`, `ChatStream copy.tsx`)

**Краткосрочная задача**

#### Проблема

В репозитории параллельно живут устаревшие и рабочие версии одного и того же:

**`validate_and_ask.py`** vs **`services/validate_and_update_memory.py`**

| | `validate_and_ask.py` | `validate_and_update_memory.py` |
|--|----------------------|----------------------------------|
| Используется в `main.py` | Нет | Да |
| Схема JSON | `amount, currency, title, source` | `intent, action, entity, parameters` |
| Импорт памяти | `from backend.app.agent.memory` (неверный путь) | `from app.agent.memory` |
| Экземпляр памяти | Создаёт свой глобальный `AgentMemory()` | Принимает как аргумент |

**`ChatStream copy.tsx`** — урезанная копия без голосового ввода, с тем же захардкоженным URL.

Также не используются: `ChatAgent.tsx`, `qwen-api.ts` (POST `/api/chat` — endpoint удалён), возможный дубликат `agent/validate_and_update_memory.py`.

#### Почему нужно исправить

- Новый разработчик может импортировать `validate_and_ask` и получить **другую схему JSON** — трудноотлавливаемые баги.
- `validate_and_ask.py` создаёт **второй экземпляр** `AgentMemory` — риск рассинхронизации состояния.
- «Copy»-файлы создают иллюзию двух актуальных вариантов UI.
- Мёртвый код увеличивает время онбординга.

#### Конечная цель

- Один валидатор: `services/validate_and_update_memory.py`.
- Один UI чата: `ChatStream.tsx`.
- Устаревшие файлы удалены или явно помечены как legacy вне основного кода.
- Документация ссылается только на актуальные модули.

**Критерии готовности:** в репозитории нет неиспользуемых дубликатов с конфlicting-схемами; импорты в `main.py` однозначны.

---

### 15.5. Миграция датасета + LoRA fine-tune Qwen3

**Среднесрочная задача**

#### Проблема

**Разрыв между обучением и runtime.**

Текущий датасет (`payment_agent.jsonl`, 7 записей):

```json
{"instruction": "Сумма 100 рублей", "output": "{\"amount\": 100, \"currency\": \"RUB\", \"title\": \"Перевод жене\", \"source\": \"Основной счёт\"}"}
```

Runtime ожидает:

```json
{
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": "зарплатная карта",
    "amount": 1000,
    "currency": 840,
    "recipient": "маме"
  }
}
```

| Аспект | Датасет | Runtime |
|--------|---------|---------|
| Поля | `title`, `source` | `intent`, `action`, `entity`, `parameters` |
| Валюта | `"RUB"`, `"BYN"` строками | ISO 4217 числом (`643`, `933`) |
| Уточнения | Текстом («Уточните сумму») | JSON `clarification_required` |
| Объём | 7 записей | Нужны сотни и более |
| Модель в скрипте | `Qwen/Qwen2.5-7B-Instruct` | Планируется Qwen3 |

Fine-tune на старом датасете **не улучшит** текущий агент — модель научится другому формату.

#### Почему нужно исправить

Сейчас точность держится на:

1. **570 строк** system prompt — дорого по токенам, хрупко при смене модели.
2. **Regex** — не покрывает все формулировки пользователей.
3. **Merge payment_data** — лечит симптом (модель подставляет значения, которых пользователь не называл).

Fine-tune на данных в актуальной JSON-схеме даёт:

- модель сама возвращает нужный JSON с меньшей зависимостью от гигантского промпта;
- меньше галлюцинаций → меньше костылей в backend;
- LoRA — дообучение без полной перезагрузки всех параметров модели.

#### Конечная цель

- Датасет в формате, совпадающем с runtime: multi-turn диалоги, `clarification_required`, финальный JSON с `intent` / `parameters`, валюта как ISO-код.
- Источники данных: логи из задачи 15.3, ручная разметка, адаптация примеров из `DIALOG_EXAMPLES`.
- Fine-tune Qwen3 через LoRA (`finetune_qwen.py` адаптирован под новую модель и формат).
- Метрики качества: доля valid JSON, корректность полей, отсутствие «додумывания» значений.
- Постепенное сокращение `SYSTEM_PROMPT` и few-shot блока по мере роста качества модели.

**Критерии готовности:** модель на тестовом наборе (50+ сценариев) стабильно выдаёт valid JSON; не подставляет amount/currency/recipient без явного указания пользователя; fine-tuned веса доступны на LLM-сервере.

---

### 15.6. Session ID / multi-user память

**Среднесрочная задача**

#### Проблема

```python
memory = AgentMemory()  # один глобальный экземпляр на весь процесс
```

SQLite — один файл `data/memory.db`. Таблицы `agent_state` и `payment_data` ограничены **одной строкой** (`CHECK (id = 1)`). API не принимает идентификатор сессии:

```
GET /api/chat/stream?prompt=...
GET /api/chat/reset          -- сбрасывает память для всех
```

**Сценарий поломки:** тестировщик A наполняет `payment_data` данными перевода; тестировщик B пишет «сделай перевод» и получает контекст A. `/api/chat/reset` от одного пользователя сбрасывает сессию всех.

#### Почему нужно исправить

- Для одного разработчика — терпимо.
- Для демо нескольким людям одновременно — данные смешиваются.
- Для интеграции в ib_bapb — у каждого клиента свой диалог; утечка контекста между пользователями (суммы, получатели, счета) **критична**.

#### Конечная цель

- Каждый диалог изолирован по `session_id` (UUID или id пользователя).
- API принимает и возвращает `session_id`; reset затрагивает только указанную сессию.
- `AgentMemory` привязан к сессии, а не к глобальному singleton.
- Frontend генерирует и хранит `session_id` (например, в `localStorage`).
- Логи и feedback содержат `session_id` для трассировки.
- Опционально: TTL для автоочистки старых сессий.

**Критерии готовности:** два параллельных клиента с разными `session_id` не видят чужие `payment_data`; reset одной сессии не затрагивает другую.

**Затронутые компоненты:** `memory.py` (схема БД), `main.py` (параметр сессии), `ChatStream.tsx` (передача id), миграция или пересоздание `memory.db`.

---

### 15.7. Связь между задачами

```
HTTP-адаптер ──► Env-конфиг ──► деплой на Qwen3-сервер
       │
       └──► Feedback + logger ──► датасет ──► fine-tune Qwen3
                                              │
Session ID ◄──────────────────────────────────┘ (логи с session_id)
       │
       └──► готовность к интеграции в ib_bapb

Удаление дубликатов ──► безопасный онбординг (можно делать параллельно)
```

Задачи 15.1 и 15.2 логически связаны: адаптер без env-конфига всё равно потребует правок кода при смене сервера. Задача 15.3 питает 15.5 данными для обучения. Задача 15.6 нужна до любого multi-user тестирования и интеграции в продукт.

---

## 16. Известные проблемы

1. **Модель «додумывает» значения** — частично компенсируется merge с `payment_data`, но промпт требует постоянной доработки.
2. **CPU inference медленный** — Qwen2.5-7B на CPU может генерировать 30–120 сек; переход на внешний сервер Qwen3 решает проблему.
3. **Один глобальный `memory`** — все пользователи делят одну сессию; нужен session_id.
4. **Несогласованность схем** — fine-tune датасет (title/source) vs runtime (intent/parameters).
5. **Dockerfile backend** — CMD `uvicorn main:app`, но приложение в `app/main.py`; образ может не собираться без правок.

---

## 17. Контакты и ресурсы

- GitLab: https://gitlab.byvmz.online/ai/ai-stream
- LLM-сервер (Qwen3): `http://192.168.100.131:8000/generate`
- Заметки по запуску: `start_frontend_backend_ollama.txt`

---

*Документ подготовлен для передачи проекта. При изменениях архитектуры обновляйте этот файл.*
