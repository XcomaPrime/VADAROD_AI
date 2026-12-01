from transformers import AutoTokenizer, AutoModelForCausalLM
from peft import PeftModel

BASE = "Qwen/Qwen2.5-7B-Instruct"  # или локальный путь к base
ADAPTER = "./qwen-lora-adapter"

tokenizer = AutoTokenizer.from_pretrained(BASE, trust_remote_code=True)
base_model = AutoModelForCausalLM.from_pretrained(BASE, trust_remote_code=True, device_map="cpu")

model = PeftModel.from_pretrained(base_model, ADAPTER)  # маленький адаптер будет применён
model.eval()

messages = [
  {"role": "system", "content": "Ты..."},
  {"role": "user", "content": "Переведи жене 100 евро"}
]

# Собираем текст по шаблону
text = ""
for m in messages:
    text += f"{m['role'].upper()}: {m['content']}\n"
text += "ASSISTANT:"

inputs = tokenizer([text], return_tensors="pt", truncation=True, max_length=2048)
gen = model.generate(
    **inputs,
    max_new_tokens=200,
    temperature=0.25,
    top_p=0.9,
    do_sample=True,
)
out = tokenizer.decode(gen[0][inputs.input_ids.shape[1]:], skip_special_tokens=True)
print(out)
