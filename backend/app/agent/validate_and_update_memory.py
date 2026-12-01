# backend/app/agent/validate_and_update_memory.py
import json
import regex as re
import os
from datetime import datetime
from app.agent.memory import AgentMemory
from app.agent.prompt_builder import prompt_builder

RE_JSON = re.compile(r"\{(?:[^{}]|(?R))*\}")
LOG_PATH = os.path.join("logs", "invalid_json.log")
os.makedirs("logs", exist_ok=True)

def log_error(error_type: str, text: str):
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now().isoformat()}] [{error_type}] {text[:1000]}\n\n")

def try_fix_json(text: str):
    # try to repair last JSON fragment
    start = text.rfind("{")
    if start == -1:
        return None
    end = text.rfind("}")
    if end == -1:
        return text[start:] + "}"
    return text[start:end+1]

def extract_last_json(text: str):
    matches = list(RE_JSON.finditer(text))
    if not matches:
        return None
    return matches[-1].group(0)

def validate_and_update_memory(agent_output: str, memory: AgentMemory):
    """
    Returns (parsed_json or None, error_code or None)
    """
    json_str = extract_last_json(agent_output)
    if not json_str:
        log_error("no_json", agent_output)
        return None, "no_json"

    try:
        parsed = json.loads(json_str)
    except Exception:
        fixed = try_fix_json(json_str)
        if not fixed:
            log_error("invalid_json", agent_output)
            return None, "invalid_json"
        try:
            parsed = json.loads(fixed)
        except Exception:
            log_error("invalid_json_after_fix", agent_output)
            return None, "invalid_json"

    # If clarification
    if isinstance(parsed, dict) and parsed.get("status") == "clarification_required":
        memory.add("assistant", json.dumps(parsed, ensure_ascii=False))
        return parsed, None

    # If final-ish JSON with 'parameters' dict
    if isinstance(parsed, dict) and parsed.get("parameters") and isinstance(parsed["parameters"], dict):
        memory.add("assistant", json.dumps(parsed, ensure_ascii=False))
        return parsed, None

    log_error("unexpected_json_structure", json_str)
    return None, "unexpected_json_structure"

def regenerate_response_if_invalid(model, tokenizer, memory, error_code: str, max_retries: int = 2):
    """
    Synchronous helper for regeneration (used via executor from async).
    """
    from transformers import TextIteratorStreamer
    import threading

    if max_retries <= 0:
        return None, f"too_many_retries_after_{error_code}"

    correction_prompt = (
        f"Предыдущий ответ содержал ошибку JSON ({error_code}). "
        "Сгенерируй корректный JSON в требуемом формате. "
        "Если не хватает данных — задай одно поле (clarification_required) и сразу завершай."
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
    for tok in streamer:
        output += tok

    parsed, err = validate_and_update_memory(output, memory)
    if err and max_retries > 0:
        return regenerate_response_if_invalid(model, tokenizer, memory, err, max_retries - 1)
    return parsed, err
