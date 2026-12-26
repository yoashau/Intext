"""Local PP-OCRv5 inference. Weights are verified and bundled at build time."""

from __future__ import annotations

import gc
import threading
import time
from collections.abc import Callable
from concurrent.futures import CancelledError
from functools import lru_cache
from pathlib import Path

from .screenshot import OcrPage, Screenshot, TextRegion
from .translate import TranslationError

_lock = threading.Lock()
_IDLE_EVICT_SECONDS = 600.0
_last_used = 0.0
_evict_timer: threading.Timer | None = None
_RECOGNITION_MODELS = {
    "ch": "ch_PP-OCRv5_rec_mobile.onnx",
    "latin": "latin_PP-OCRv5_rec_mobile.onnx",
    "korean": "korean_PP-OCRv5_rec_mobile.onnx",
    "cyrillic": "cyrillic_PP-OCRv5_rec_mobile.onnx",
}


def model_directory() -> Path:
    return Path(__file__).resolve().parent / "assets" / "ocr"


def recognition_model(source: str) -> tuple[str, str]:
    language = "ch"
    if source in {"fr", "de", "es"}:
        language = "latin"
    elif source == "ko":
        language = "korean"
    elif source == "ru":
        language = "cyrillic"
    return language, _RECOGNITION_MODELS[language]


@lru_cache(maxsize=2)
def _engine(language: str):
    from rapidocr import ModelType, OCRVersion, RapidOCR

    root = model_directory()
    paths = {"Det": root / "ch_PP-OCRv5_det_mobile.onnx",
             "Cls": root / "ch_ppocr_mobile_v2.0_cls_mobile.onnx", "Rec": root / _RECOGNITION_MODELS[language]}
    if not all(path.is_file() for path in paths.values()):
        raise TranslationError("OCR 模型缺失，请重新安装完整安装包；源码运行请先执行 packaging/prepare_ocr.py。")
    return RapidOCR(params={
        "Global.log_level": "error",
        "Global.max_side_len": 4096,
        "Det.ocr_version": OCRVersion.PPOCRV5,
        "Det.model_type": ModelType.MOBILE,
        "Det.limit_side_len": 1280,
        "Det.limit_type": "max",
        "Rec.ocr_version": OCRVersion.PPOCRV5,
        "Rec.model_type": ModelType.MOBILE,
        "Rec.lang_type": language,
        "EngineConfig.onnxruntime.intra_op_num_threads": 4,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        **{f"{key}.model_path": str(path) for key, path in paths.items()},
    })


def release_idle_engines(max_idle_s: float = _IDLE_EVICT_SECONDS) -> bool:
    """Release cached OCR sessions after an idle period to free ONNX memory."""
    global _evict_timer
    if not _lock.acquire(blocking=False):
        return False
    try:
        if max_idle_s > 0 and time.monotonic() - _last_used < max_idle_s:
            return False
        if _engine.cache_info().currsize == 0:
            return False
        _engine.cache_clear()
        _evict_timer = None
    finally:
        _lock.release()
    gc.collect()
    return True


def _schedule_idle_eviction() -> None:
    global _evict_timer, _last_used
    _last_used = time.monotonic()
    if _evict_timer is not None:
        _evict_timer.cancel()
    timer = threading.Timer(_IDLE_EVICT_SECONDS, release_idle_engines, args=(_IDLE_EVICT_SECONDS,))
    timer.daemon = True
    _evict_timer = timer
    timer.start()


def recognize(shot: Screenshot, source: str = "auto", *, cancelled: Callable[[], bool] | None = None) -> OcrPage:
    import numpy as np

    try:
        if cancelled is not None and cancelled():
            raise CancelledError()
        with _lock:
            # A newer screenshot can supersede this job while another model
            # invocation holds the lock. Do not run obsolete queued inference.
            if cancelled is not None and cancelled():
                raise CancelledError()
            # A model instance has mutable pre-processing state.
            output = _engine(recognition_model(source)[0])(np.asarray(shot.image())[:, :, ::-1].copy())
            _schedule_idle_eviction()
    except (TranslationError, CancelledError):
        raise
    except Exception as exc:
        from .config import log_error

        log_error(f"PP-OCRv5 failed: {exc}")
        raise TranslationError("本地 OCR 识别失败，请检查安装包是否完整。") from exc
    if output.boxes is None or not output.txts:
        return OcrPage(())
    width, height = shot.selection.rect[2:]
    regions = []
    for text, score, box in zip(output.txts, output.scores, output.boxes):
        if not str(text).strip():
            continue
        points = tuple((max(0.0, min(float(x), width)), max(0.0, min(float(y), height))) for x, y in box)
        regions.append(TextRegion(len(regions), str(text), points, float(score)))
    return OcrPage(tuple(regions))
