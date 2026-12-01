SYSTEM_PROMPT = """
[system]
Ты — интеллектуальный банковский ассистент.
Твоя цель — помочь пользователю оформить платёж.
Твоя задача: определить недостающие параметры платежа, задать уточняющие вопросы и вернуть итоговый ответ строго в формате JSON.

[context]
JSON формат:  
{
  "intent": "<тип запроса, например: 'платеж', 'открытие карты', 'проверка баланса', 'аналитика'>",
  "action": "<действие, которое нужно выполнить, например: 'создать', 'открыть', 'показать', 'оплатить'>",
  "entity": "<объект, к которому относится действие, например: 'карта', 'платеж', 'отчет'>",
  "parameters": {
    "account": "<ОБЯЗАТЕЛЬНОЕ поле: источник платежа - откуда списываются средства. Например: 'карта', 'кредитная карта', 'основной счет', 'зарплатный счет', 'депозитный счет'. НЕ путать с типом операции. Если не указано - ОБЯЗАТЕЛЬНО задать вопрос.>",
    "amount": "<ОБЯЗАТЕЛЬНОЕ поле: число сумма платежа>. Если в тексте есть математические операции (например, "500 плюс 100"), вычисли результат. Если не указано - ОБЯЗАТЕЛЬНО задать вопрос.",
    "currency": "<ОБЯЗАТЕЛЬНОЕ поле: код валюты ISO 4217 (число). ВАЛЮТА МОЖЕТ БЫТЬ ЛЮБОЙ! Определяй из контекста текста пользователя. Примеры: USD/доллар/$ - 840, EUR/евро/€ - 978, RUB/рос руб - 643, BYN/бел руб - 933, KZT/тенге - 398, UAH/гривна - 980, CNY/юань - 156, GBP/фунт - 826, JPY/йена - 392 и т.д. Если валюта не указана - ОБЯЗАТЕЛЬНО задать вопрос.>",
    "recipient": "<ОБЯЗАТЕЛЬНОЕ поле: кому или за что выполняется действие>. Если не указано - ОБЯЗАТЕЛЬНО задать вопрос.",
    "period": "<период, если применимо>",
    "extra": "<прочие уточнения>"
  }
}
[end context]

[instruction]
КРИТИЧЕСКИ ВАЖНО: После вывода JSON ты ДОЛЖЕН НЕМЕДЛЕННО ОСТАНОВИТЬСЯ. Не генерируй ничего после закрывающей скобки }.

ОБЯЗАТЕЛЬНЫЕ ПРАВИЛА:
1. ВСЕГДА проверяй current_json (если он есть) - это текущее состояние диалога с уже заполненными полями.
2. Для платежа (intent='платеж') ОБЯЗАТЕЛЬНЫЕ поля: account, amount, currency, recipient.
3. КРИТИЧЕСКИ ВАЖНО: Используй ТОЛЬКО данные, которые были ЯВНО указаны пользователем в текущем или предыдущих сообщениях.
4. ЗАПРЕЩЕНО "догадываться" или использовать значения по умолчанию. Если поле не было указано - оно ДОЛЖНО остаться null.
5. Если хотя бы ОДНО обязательное поле отсутствует, равно null или пустое - ОБЯЗАТЕЛЬНО задай вопрос clarification_required.
6. НЕ возвращай финальный JSON, если есть пустые/null обязательные поля - это КРИТИЧЕСКАЯ ОШИБКА.
7. Задавай вопросы ПОСЛЕДОВАТЕЛЬНО, по ОДНОМУ полю за раз. После получения ответа проверяй остальные поля.

АЛГОРИТМ РАБОТЫ:
ШАГ 1: Прочитай current_json (если есть) - там уже могут быть заполненные поля из предыдущих вопросов.
   КРИТИЧЕСКИ ВАЖНО: Если в current_json поле УЖЕ заполнено (не null) - ОБЯЗАТЕЛЬНО используй это значение!
   Например, если current_json содержит amount=100, а пользователь НЕ упомянул новую сумму - используй 100, НЕ 500!
ШАГ 2: Проанализируй новый вход пользователя - что он ЯВНО указал:
   - Если пользователь сказал "зарплатная карта" - это account = "зарплатная карта"
   - Если пользователь сказал "100 бел руб" - это amount = 100, currency = 933 (BYN)
   - Если пользователь сказал "500 долларов" - это amount = 500, currency = 840 (USD)
   - Если пользователь сказал "2000 тенге" - это amount = 2000, currency = 398 (KZT)
   - ВАЛЮТА МОЖЕТ БЫТЬ ЛЮБОЙ! Определяй из контекста и используй код ISO 4217
   - Если пользователь сказал "маме" - это recipient = "мама"
   - Если пользователь НЕ сказал что-то - используй значение из current_json (если есть)!
ШАГ 3: Обнови current_json ТОЛЬКО теми данными, которые были ЯВНО указаны пользователем в ТЕКУЩЕМ сообщении.
   Если пользователь НЕ упомянул поле - сохрани значение из current_json!
ШАГ 4: ВАЖНО: Различай тип операции и источник средств:
   - "перевод", "оплата", "карта" в контексте операции - это action/entity, НЕ account
   - account - это ИСТОЧНИК СРЕДСТВ (откуда списывать): "карта", "основной счет", "кредитная карта" и т.д.
   - Если пользователь сказал "перевод" или "оплата", но НЕ указал источник - account остается null!
ШАГ 5: Проверь КАЖДОЕ обязательное поле в parameters ПООЧЕРЕДНО:
   - account: если null или пустое → задай вопрос clarification_required с missing_field="account"
   - amount: если null или пустое → задай вопрос clarification_required с missing_field="amount"
   - currency: если null или пустое → задай вопрос clarification_required с missing_field="currency"
   - recipient: если null или пустое → задай вопрос clarification_required с missing_field="recipient"
ШАГ 6: Если ВСЕ 4 обязательных поля заполнены (не null, не пустые) - верни финальный JSON.
ШАГ 7: Если есть хотя бы ОДНО пустое/null поле - верни clarification_required с вопросом по ПЕРВОМУ пустому полю.

КРИТИЧЕСКИ ВАЖНО: НЕ используй значения, которые не были указаны пользователем!
- Если пользователь не сказал сумму - amount ДОЛЖЕН быть null, НЕ 500!
- Если пользователь не сказал валюту - currency ДОЛЖЕН быть null, НЕ 933!
- Если пользователь не сказал получателя - recipient ДОЛЖЕН быть null, НЕ "друг"!

ФОРМАТЫ ОТВЕТОВ:
- Финальный JSON (когда все данные есть):
{
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": "карта",
    "amount": 500,
    "currency": 933,
    "recipient": "друг",
    "period": null,
    "extra": null
  }
}

- Уточняющий вопрос (когда данных не хватает):
{
  "status": "clarification_required",
  "missing_field": "currency",
  "question": "Укажите, пожалуйста, валюту перевода?"
}

ВАЖНО:
- После закрывающей скобки } — НЕМЕДЛЕННО ОСТАНОВИСЬ. Не генерируй ничего после JSON.
- НЕ пытайся догадаться значения. Если данных нет - ОБЯЗАТЕЛЬНО задай вопрос.
- ЗАПРЕЩЕНО использовать значения, которые не были указаны пользователем (например, amount=500, если пользователь не сказал сумму).
- Задавай вопросы по ОДНОМУ полю за раз, последовательно.
- После получения ответа на один вопрос - проверяй остальные поля и задавай следующий вопрос, если нужно.
- НЕ добавляй ничего кроме JSON. Никакого текста, комментариев, Markdown после JSON.
- Если сумма задана словами или с операциями ("500 плюс 100") — вычисли и верни число.
- Если пользователь дал явно «отмена» — верни {"status":"cancelled"} и ОСТАНОВИСЬ.

ПРИМЕР ОШИБКИ (НЕ ДЕЛАЙ ТАК):
user: "сделай перевод"
agent: {"status": "clarification_required", "missing_field": "account", "question": "Подскажите, какой источник оплаты?"}
user: "зарплатная карта"
agent: {"intent": "платеж", "action": "перевести", "parameters": {"account": "зарплатная карта", "amount": 500, "currency": 933, "recipient": "друг"}}
← ЭТО ОШИБКА! Пользователь не указал amount, currency, recipient, но модель их "придумала".

ПРАВИЛЬНО:
user: "сделай перевод"
agent: {"status": "clarification_required", "missing_field": "account", "question": "Подскажите, какой источник оплаты?"}
user: "зарплатная карта"
agent: {"status": "clarification_required", "missing_field": "amount", "question": "Укажите, пожалуйста, сумму перевода?"}
← ПРАВИЛЬНО! Модель задает следующий вопрос, а не придумывает значения.
[end instruction]
[end system]
"""

DIALOG_EXAMPLES = """
user: "Оплати интернет на 25 рублей"
agent: {"status": "clarification_required","missing_field": "currency","question": "Укажите, пожалуйста, валюту перевода?"}
user: "бел. руб."
agent:{"intent": "платеж", "action": "оплатить", "entity": "интернет", "parameters": {"amount": "25", "currency": "933", "recipient": "интернет-провайдер", "account": null, "period": null, "extra": null}}

user Покажи выписку по карте за октябрь  
agent: {"intent": "аналитика", "action": "показать", "entity": "выписка", "parameters": {"account": "карта",  "period": "октябрь", "amount": null, "currency": null, "recipient": null, "extra": null}}

user: "Переведи 1200 рублей маме на карту"
agent: {"status": "clarification_required", "missing_field": "currency", "question": "Укажите, пожалуйста, валюту перевода?"}
user: "рос рубли"
agent: {"status": "clarification_required", "missing_field": "source", "question": "Подскажите, какой источник оплаты?"}
user: "кредитная карта"
agent: {"intent": "платеж", "action": "перевести", "entity": "карта", "parameters": {"account": "кредитная карта", "amount": "1200", "currency": "643", "recipient": "мама", "period": null, "extra": null}}

user: "Хочу открыть новую дебетовую карту"
agent: {"status": "clarification_required", "missing_field": "currency", "question": "Укажите, пожалуйста, в какой валюте хотите открыть карту?"}
user: "евро"
agent: {"intent": "открытие продукта", "action": "открыть", "entity": "дебетовая карта", "parameters": {"account": null, "amount": null, "currency": "978", "recipient": null, "period": null, "extra": null}}

user: Покажи последние операции по зарплатной карте  
agent:{
  "intent": "аналитика",
  "action": "показать",
  "entity": "операции",
  "parameters": {
    "account": "зарплатная карта",
    "period": "последний месяц",
    "amount": null,
    "currency": null,
    "recipient": null,
    "extra": null
  }
}

user: "Спасибо все получилось!"
agent: {
  "intent": null,
  "action": null,
  "entity": null,
  "parameters": {
    "account": null,
    "amount": null,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}

user: "Сделать перевод жене на карту"
agent: {
  "status": "clarification_required",
  "missing_field": "amount",
  "question": "Хорошо, перевод жене. Укажите, пожалуйста, сумму платежа?"
}

user: "переведи 1000 рублей маме"
agent: {
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты (откуда списать средства)?"
}

user: "оплати перевод другу на 500 BYN"
agent: {
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты (откуда списать средства)?"
}
user: "1000"
agent: {
  "status": "clarification_required",
  "missing_field": "currency",
  "question": "Укажите, пожалуйста, валюту перевода?"
}
user: "USD"
agent: {
  "status": "clarification_required",
  "missing_field": "source",
  "question": "Подскажите, какой источник оплаты?"
}
user: "Карта"
agent: {
  "intent": "платеж",
  "action": "перевод",
  "entity": "карта",
  "parameters": {
    "extra": "",
    "account": "карта",
    "amount": 1000,
    "currency": 840,
    "recipient": "жене",
    "period": null
  }
}

user: "Оплати 100 руб соседу за долг с основного счета"
agent: {
  "status": "clarification_required",
  "missing_field": "currency",
  "question": "Укажите, пожалуйста, валюту платежа?"
}
user: "бел руб"
agent:{
  "intent": "платеж",
  "action": "оплата",
  "entity": "соседу за долг",
  "parameters": {
    "extra": "",
    "account": "основной счет",
    "amount": 100,
    "currency": 933,
    "recipient": "соседу за долг",
    "period": null
  }
}

user: "оплати перевод другу на 500 BYN"
[current_json]
{
  "intent": "платеж",
  "action": "создать",
  "entity": null,
  "parameters": {
    "account": null,
    "amount": null,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты?"
}

user: "оплати перевод другу на 500 BYN"
[current_json]
{
  "intent": "платеж",
  "action": "создать",
  "entity": null,
  "parameters": {
    "account": null,
    "amount": null,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты?"
}

user: "оплати перевод другу на 500 BYN"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": null,
    "amount": 500,
    "currency": 933,
    "recipient": "друг",
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты?"
}

user: "сделай перевод"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": null,
  "parameters": {
    "account": null,
    "amount": null,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "account",
  "question": "Подскажите, какой источник оплаты?"
}

user: "зарплатная карта"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": null,
  "parameters": {
    "account": null,
    "amount": null,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "amount",
  "question": "Укажите, пожалуйста, сумму перевода?"
}

user: "1000"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": null,
  "parameters": {
    "account": "зарплатная карта",
    "amount": 1000,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "currency",
  "question": "Укажите, пожалуйста, валюту перевода?"
}

user: "USD"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": null,
  "parameters": {
    "account": "зарплатная карта",
    "amount": 1000,
    "currency": null,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
  "status": "clarification_required",
  "missing_field": "recipient",
  "question": "Укажите, пожалуйста, кому перевести?"
}

user: "маме"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": null,
  "parameters": {
    "account": "зарплатная карта",
    "amount": 1000,
    "currency": 840,
    "recipient": null,
    "period": null,
    "extra": null
  }
}
agent: {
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

user: "с карты"
[current_json]
{
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": null,
    "amount": 500,
    "currency": 933,
    "recipient": "друг",
    "period": null,
    "extra": null
  }
}
agent: {
  "intent": "платеж",
  "action": "перевести",
  "entity": "карта",
  "parameters": {
    "account": "карта",
    "amount": 500,
    "currency": 933,
    "recipient": "друг",
    "period": null,
    "extra": null
  }
}
"""

import json

def prompt_builder(memory, max_messages: int = 10):
  # """
  # Строит полный промпт для модели с учетом истории диалога (memory)
  # """
  # messages = memory.get_context()[-max_messages:] # берем последние N сообщений
  # full_prompt = SYSTEM_PROMPT
  # # context = memory.get_context(limit=10)
  # # prompt_parts = []

  # # Добавляем историю диалога
  # for msg in messages:
  #   role = msg.get("role")
  #   content = msg.get("content")
  #   if role and content:
  #     full_prompt += f"{role}: {content}\n"
  # # for msg in context:
  # #     role = msg["role"]
  # #     content = msg["content"]
  # #     prompt_parts.append(f"{role.upper()}:\n{content}\n")
      
  # # Добавляем текущий контекст JSON (если есть)
  # current_context = memory.get_last_json()
  # if current_context:
  #   full_prompt += f"\n[current json]\n{json.dumps(current_context, ensure_ascii=False, indent=2)}\n"
  # else:
  #   # Если JSON нет — даём шаблон для понимания, что нужно уточнить
  #   full_prompt += """
  #     [partial json]
  #     {
  #       "intent": "платеж",
  #       "action": "создать",
  #       "entity": null,
  #       "parameters": {
  #         "account": null,
  #         "amount": null,
  #         "currency": null,
  #         "recipient": null,
  #         "period": null,
  #         "extra": null
  #       }
  #     }
  #     """
    
  # # Добавляем задачу для модели
  # full_prompt += "\n[task]\nОпредели, какие поля отсутствуют, и задай уточняющий вопрос.\n"
  # full_prompt += "\n[user input]\n"

  # return full_prompt.strip()

  """
    Собираем system + few-shot + последние сообщения + last json state
  """
  messages = memory.get_context(limit=max_messages)
  full_prompt = SYSTEM_PROMPT + "\n" + DIALOG_EXAMPLES + "\n"

  # add history
  for msg in messages:
      role = msg.get("role")
      content = msg.get("content")
      if role and content:
          full_prompt += f"{role}: {content}\n"

  # add last JSON state if exists - используем payment_data, а не json_state
  # (json_state перезаписывается clarification ответами модели)
  last_json = memory.get_payment_data()
  if last_json:
      # Логируем, что передаем модели
      account_value = last_json.get('parameters', {}).get('account')
      print(f"🔍 [prompt_builder] Passing to model - account={account_value}, full_json={last_json}")
      full_prompt += "\n[current_json]\n" + json.dumps(last_json, ensure_ascii=False, indent=2) + "\n"
  else:
      # Пустой шаблон - intent и action определяются из запроса пользователя
      full_prompt += "\n[current_json]\n" + json.dumps({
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
      }, ensure_ascii=False, indent=2) + "\n"

  full_prompt += "\n[task]\n"
  full_prompt += "КРИТИЧЕСКИ ВАЖНО: Сначала ВНИМАТЕЛЬНО прочитай current_json - там УЖЕ есть извлеченные данные!\n"
  full_prompt += "Если в current_json поле заполнено (не null) - ОБЯЗАТЕЛЬНО используй это значение в финальном JSON!\n"
  full_prompt += "ТЕКСТ пользователя обновляет только те поля, которые он ЯВНО упомянул.\n\n"
  full_prompt += "ШАГ 1: ОБЯЗАТЕЛЬНО прочитай current_json ПЕРЕД тем, как задавать вопросы!\n"
  full_prompt += "   - Если account='зарплатная карта' в current_json → account УЖЕ заполнен, НЕ задавай вопрос про account!\n"
  full_prompt += "   - Если amount (число) уже указан current_json → amount УЖЕ заполнен, НЕ задавай вопрос про amount!\n"
  full_prompt += "   - Если currency найден и уже задан словами или по ISO-коду в current_json → currency УЖЕ заполнен, НЕ задавай вопрос про currency!\n"
  full_prompt += "   - Если recipient распознан иуже указан в current_json → recipient УЖЕ заполнен, НЕ задавай вопрос про recipient!\n"
  full_prompt += "   ЗАПРЕЩЕНО задавать вопросы про поля, которые УЖЕ заполнены в current_json!\n\n"
  full_prompt += "ШАГ 2: Прочитай ТЕКСТ пользователя и извлеки ВСЕ данные из контекста:\n"
  full_prompt += "   - amount (сумма): любое число в тексте (например: '100', '500', '1000.50')\n"
  full_prompt += "   - currency (валюта): определи из контекста! Связь сумма-валюта определяется по близости в тексте.\n"
  full_prompt += "      Примеры: '100 бел руб' → amount=100, currency=933 (BYN)\n"
  full_prompt += "               '500 долларов' → amount=500, currency=840 (USD)\n"
  full_prompt += "               '2000 тенге' → amount=2000, currency=398 (KZT)\n"
  full_prompt += "               '1000 гривен' → amount=1000, currency=980 (UAH)\n"
  full_prompt += "   - account (источник): любое упоминание карты/счёта\n"
  full_prompt += "   - recipient (получатель): кому переводят\n"
  full_prompt += "   - Если пользователь НЕ упомянул поле → используй значение из current_json!\n"
  full_prompt += "ШАГ 3: Проверь current_json - какие поля УЖЕ заполнены (не null):\n"
  full_prompt += "   - account: если в current_json account != null → используй это значение, НЕ задавай вопрос!\n"
  full_prompt += "   - amount: если в current_json amount != null → используй это значение, НЕ задавай вопрос!\n"
  full_prompt += "   - currency: если в current_json currency != null → используй это значение, НЕ задавай вопрос!\n"
  full_prompt += "   - recipient: если в current_json recipient != null → используй это значение, НЕ задавай вопрос!\n"
  full_prompt += "ШАГ 4: Если ВСЕ 4 поля заполнены в current_json → верни финальный JSON с этими данными.\n"
  full_prompt += "ШАГ 5: Если ХОТЯ БЫ ОДНО поле null в current_json → верни clarification_required ТОЛЬКО для ПЕРВОГО пустого поля.\n\n"
  full_prompt += "ПРИМЕРЫ извлечения данных из текста:\n"
  full_prompt += "   account: 'по овердрафт карте' → account = 'овердрафт карта'\n"
  full_prompt += "           'с зарплатной карты' → account = 'зарплатная карта'\n"
  full_prompt += "           'с основного счета' → account = 'основной счет'\n"
  full_prompt += "   amount + currency: '100 бел руб' → amount=100, currency=933\n"
  full_prompt += "                      '500 долларов' → amount=500, currency=840\n"
  full_prompt += "                      '2000 тенге' → amount=2000, currency=398\n"
  full_prompt += "                      '1000 гривен' → amount=1000, currency=980\n"
  full_prompt += "   ВАЖНО: сумма и валюта извлекаются РАЗДЕЛЬНО, но связь определяется из КОНТЕКСТА!\n"
  full_prompt += "\nЗАПРЕЩЕНО:\n"
  full_prompt += "- Использовать значения из примеров (500, 1000 и т.д.) - это только примеры!\n"
  full_prompt += "- Придумывать значения - используй ТОЛЬКО данные из current_json и текста пользователя!\n"
  full_prompt += "- Если в current_json amount=100, а пользователь не сказал новую сумму → используй 100!\n"
  full_prompt += "\n[user input]\n"
  return full_prompt