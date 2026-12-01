# app/logger.py
import json
from datetime import datetime

def log_interaction(user_id: str, prompt: str, response: str):
    entry = {
        "timestamp": datetime.now().isoformat(),
        "user_id": user_id,
        "instruction": prompt,
        "output": response
    }
    with open("data/conversation_log.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
