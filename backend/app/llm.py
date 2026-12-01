# backend/app/llm.py
from transformers import AutoTokenizer, AutoModelForCausalLM
import os
import asyncio

MODEL_PATH = os.path.join(os.path.dirname(__file__), "../../ollama/models/Qwen2.5-7B")
# MODEL_PATH = os.path.abspath(os.getenv("MODEL_PATH", "ollama/models/Qwen2.5-7B"))

# load tokenizer & model (local_files_only)
tokenizer = AutoTokenizer.from_pretrained(MODEL_PATH, local_files_only=True, trust_remote_code=True)
model = AutoModelForCausalLM.from_pretrained(MODEL_PATH, local_files_only=True, trust_remote_code=True)

# --- async_generate adapter (if model lacks native async) ---
async def async_generate_adapter(**kwargs):
    """
    Запускает блокирующую model.generate в executor, декодирует результат и
    возвращает async-генератор по символам (символьный стрим).
    """
    loop = asyncio.get_running_loop()

    # remove streamer key if present — adapter does not use TextIteratorStreamer
    gen_kwargs = {k: v for k, v in kwargs.items() if k != "streamer"}

    outputs = await loop.run_in_executor(None, lambda: model.generate(**gen_kwargs))
    text = tokenizer.decode(outputs[0], skip_special_tokens=True)
    # yield by small chunks (characters)
    for ch in text:
        yield ch
    return

# attach if model has no async_generate
if not hasattr(model, "async_generate"):
    model.async_generate = async_generate_adapter
