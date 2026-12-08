import importlib.util
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger("krama_asr")

BASE_DIR = Path(__file__).resolve().parent.parent
MODEL_DIR = BASE_DIR / "models" / "krama-asr-khmer-onnx"

_LOAD_LOCK = threading.Lock()
_INFER_LOCK = threading.Lock()
_KRAMA_MOD = None
_KRAMA_MODEL = None
_KRAMA_TOKENS = None
_KRAMA_FAILED = False


def is_available() -> bool:
    if os.getenv("DISABLE_KRAMA", "").strip().lower() in ("1", "true", "yes"):
        return False
    return (MODEL_DIR / "encoder.int8.onnx").exists() and (MODEL_DIR / "krama_onnx.py").exists()


def _ensure_loaded() -> bool:
    global _KRAMA_MOD, _KRAMA_MODEL, _KRAMA_TOKENS, _KRAMA_FAILED
    if _KRAMA_MODEL is not None:
        return True
    if _KRAMA_FAILED or not is_available():
        return False

    with _LOAD_LOCK:
        if _KRAMA_MODEL is not None:
            return True
        if _KRAMA_FAILED or not is_available():
            return False
        try:
            spec = importlib.util.spec_from_file_location("krama_onnx", str(MODEL_DIR / "krama_onnx.py"))
            if not spec or not spec.loader:
                _KRAMA_FAILED = True
                return False
            mod = importlib.util.module_from_spec(spec)
            sys.modules["krama_onnx"] = mod
            spec.loader.exec_module(mod)
            has_dec = (MODEL_DIR / "decoder.int8.onnx").exists()
            model, tokens = mod.load_model(str(MODEL_DIR), num_threads=4, load_decoder=has_dec)
            _KRAMA_MOD = mod
            _KRAMA_MODEL = model
            _KRAMA_TOKENS = tokens
            logger.info("Krama Khmer ASR ONNX INT8 loaded cleanly (vocab=%d, decoder=%s)", len(tokens), has_dec)
            return True
        except Exception as exc:
            logger.warning("Krama Khmer ASR unavailable: %s", exc)
            _KRAMA_FAILED = True
            return False


def transcribe_wav(wav_path: str, use_beam5: bool = True) -> str:
    """
    Offline 100%-free Khmer neural ASR (Krama ONNX INT8, trained on 1,568h real Cambodian speech).
    - Zero API quota, zero 429/503, zero en-US hallucinations, thread-safe!
    - use_beam5=False (Greedy CTC): ~0.3-0.6s per live chunk (ultra-fast for Live Recording!)
    - use_beam5=True  (Beam-5 + 3L Decoder): 3.34% macro CER (highest precision for Upload & Telegram!)
    """
    if not _ensure_loaded():
        return ""
    try:
        dec_ok = bool(use_beam5 and _KRAMA_MODEL is not None and _KRAMA_MODEL.decoder_sess is not None)
        with _INFER_LOCK:
            txt = _KRAMA_MOD.transcribe(
                _KRAMA_MODEL,
                _KRAMA_TOKENS,
                str(wav_path),
                use_decoder=dec_ok,
                beam_size=5 if dec_ok else 1,
            )
        return (txt or "").strip()
    except Exception as exc:
        logger.warning("Krama transcribe_wav failed: %s", exc)
        return ""
