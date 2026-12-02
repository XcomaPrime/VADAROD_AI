import os
from functools import cache
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool


router = APIRouter()
MODEL_PATH = Path(os.getenv("VOICE_MODEL_PATH", Path(__file__).resolve().parents[1] / "models/whisper-base"))
MAX_AUDIO_BYTES = 4 * 1024 * 1024
SAMPLE_RATE = 16000
MAX_AUDIO_SECONDS = 25
CONTENT_TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav", "audio/x-wav"}


@cache
def speech_model():
    from faster_whisper import WhisperModel

    if not all((MODEL_PATH / name).is_file() for name in ("model.bin", "config.json", "tokenizer.json")):
        raise FileNotFoundError("Local speech model is not installed")
    return WhisperModel(str(MODEL_PATH), device="cpu", compute_type="int8", cpu_threads=4, local_files_only=True)


def transcribe(audio: bytes):
    from av.error import FFmpegError
    from faster_whisper.audio import decode_audio

    try:
        samples = decode_audio(BytesIO(audio), sampling_rate=SAMPLE_RATE)
    except (FFmpegError, ValueError) as error:
        raise HTTPException(400, "Не удалось прочитать запись. Запишите команду заново.") from error
    if samples.size > SAMPLE_RATE * MAX_AUDIO_SECONDS:
        raise HTTPException(413, "Запись слишком длинная. Запишите короткую команду.")
    if not samples.size:
        raise HTTPException(422, "В записи не слышно речи.")

    try:
        segments, _ = speech_model().transcribe(
            samples, language="ru", beam_size=3, vad_filter=True, condition_on_previous_text=False,
            initial_prompt="Банковские операции: платёж, контрагент, УНП, БИК, IBAN, остаток на счёте, BYN.",
        )
        recognized = [segment for segment in segments if segment.text.strip()]
        text = " ".join(segment.text.strip() for segment in recognized)
    except (ImportError, OSError, RuntimeError) as error:
        raise HTTPException(503, "Локальная модель распознавания недоступна.") from error
    if not text:
        raise HTTPException(422, "В записи не слышно речи. Попробуйте ещё раз.")
    return text, any(segment.avg_logprob < -0.85 for segment in recognized)


@router.post("/api/voice/transcribe")
async def transcribe_voice(request: Request):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in CONTENT_TYPES:
        raise HTTPException(415, "Формат аудио не поддерживается.")
    audio = bytearray()
    async for chunk in request.stream():
        if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Запись превышает 4 МБ.")
        audio.extend(chunk)
    if not audio:
        raise HTTPException(400, "Запись пустая.")
    try:
        text, uncertain = await run_in_threadpool(transcribe, bytes(audio))
    except ImportError as error:
        raise HTTPException(503, "Локальное распознавание не установлено.") from error
    return {"text": text, "needsReview": uncertain}
