from huggingface_hub import snapshot_download
import os

# Папка, куда будем скачивать модель
# model_dir = os.path.abspath("ollama/models/Qwen2.5-7B-Instruct-AWQ")
model_dir = os.path.abspath("ollama/models/Qwen2.5-7B")

# Скачиваем модель
snapshot_download(
    repo_id="Qwen/Qwen2.5-7B",
    cache_dir=model_dir,
    local_dir=model_dir,
    local_dir_use_symlinks=False  # Копируем файлы в папку
)

print("Model downloaded successfully!")