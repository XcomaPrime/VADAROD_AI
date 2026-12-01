# retrain.sh
source qwen_finetune_env/bin/activate
python prepare_dataset.py
python finetune_qwen.py
