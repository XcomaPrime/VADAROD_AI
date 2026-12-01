model = AutoModelForCausalLM.from_pretrained("finetuned_qwen_agent")
# Загружаем старые веса LoRA
model = get_peft_model(model, lora_config)
# Продолжаем обучение с новыми примерами

