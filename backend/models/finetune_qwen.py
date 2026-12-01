from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments, DataCollatorForSeq2Seq
from datasets import load_dataset
from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
import torch
import json

# === Конфигурация ===
MODEL_ID = "Qwen/Qwen2.5-7B-Instruct"
DATA_PATH = "../data/payment_agent.jsonl"
OUTPUT_DIR = "./finetuned_qwen_agent"

# === 1. Загружаем токенизатор и датасет ===
# tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
tokenizer = AutoTokenizer.from_pretrained(MODEL_ID, trust_remote_code=True, use_fast=False)
dataset = load_dataset("json", data_files=DATA_PATH, split="train")

# def tokenize(example):
#     # Формируем обучающий текст
#     prompt = f"user: {example['instruction']}\nagent: {example['output']}"
#     return tokenizer(prompt, truncation=True, padding="max_length", max_length=512)

# tokenized = dataset.map(tokenize, batched=False)
def preprocess_example(ex):
    # ex: {"messages":[...], "assistant":"..."}
    system_and_messages = ""
    for m in ex["messages"]:
        system_and_messages += f"{m['role'].upper()}: {m['content']}\n"
    prompt = system_and_messages + "ASSISTANT:"
    target = ex["assistant"].strip()
    full = prompt + "\n" + target
    tokenized = tokenizer(full, truncation=True, padding="max_length", max_length=2048)
    tokenized["labels"] = tokenized["input_ids"].copy()
    return tokenized

dataset = dataset.map(preprocess_example, remove_columns=dataset.column_names)

data_collator = DataCollatorForSeq2Seq(tokenizer, model=model, padding="longest")

# === 2. Загружаем модель ===
# если применять 4-bit -> prepare_model_for_kbit_training(model)
model = AutoModelForCausalLM.from_pretrained(
    MODEL_ID,
    torch_dtype="auto",
    trust_remote_code=True,
    device_map="auto"
)

# === 3. Конфигурация LoRA (легкий fine-tune без полной переобучения) ===
lora_config = LoraConfig(
    r=8,
    lora_alpha=16,
    target_modules=["q_proj", "v_proj"],
    # lora_alpha=32,
    # target_modules=["q_proj","k_proj","v_proj","o_proj"],
    lora_dropout=0.05,
    bias="none",
    task_type="CAUSAL_LM"
)
model = get_peft_model(model, lora_config)
model.print_trainable_parameters()

# === 4. Настройки обучения ===
training_args = TrainingArguments(
    output_dir=OUTPUT_DIR,
    per_device_train_batch_size=1,
    gradient_accumulation_steps=8, #4,
    num_train_epochs=3,
    learning_rate=2e-4,
    fp16=False, # True если GPU и поддержка
    logging_steps=10,
    save_total_limit=3,
    save_strategy="epoch",
    save_steps=1000,
    report_to="none",
    optim="adamw_torch",
    remove_unused_columns=False,
)

# === 5. Trainer ===
trainer = Trainer(
    model=model,
    args=training_args,
    train_dataset=dataset,
    data_collator=data_collator
)

# === 6. Запуск обучения ===
trainer.train()

# === 7. Сохраняем дообученную модель ===
trainer.save_model(OUTPUT_DIR)
model.save_pretrained(OUTPUT_DIR)
tokenizer.save_pretrained(OUTPUT_DIR)
