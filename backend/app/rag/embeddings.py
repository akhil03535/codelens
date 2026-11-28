from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, List, Protocol

from app.config.settings import settings

if TYPE_CHECKING:
    import numpy as np

logger = logging.getLogger(__name__)


class _Encoder(Protocol):
    def encode(
        self,
        texts: List[str],
        batch_size: int,
        show_progress_bar: bool,
        convert_to_numpy: bool,
        normalize_embeddings: bool,
    ) -> np.ndarray: ...


class _OnnxEmbeddingModel:
    def __init__(self) -> None:
        import numpy as np
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        from tokenizers import Tokenizer

        model_dir = Path(
            snapshot_download(
                "sentence-transformers/all-MiniLM-L6-v2",
                allow_patterns=[
                    "1_Pooling/config.json",
                    "onnx/model.onnx",
                    "sentence_bert_config.json",
                    "tokenizer.json",
                ],
            )
        )
        with (model_dir / "sentence_bert_config.json").open(encoding="utf-8") as file:
            sentence_config = json.load(file)
        with (model_dir / "1_Pooling/config.json").open(encoding="utf-8") as file:
            pooling_config = json.load(file)

        if not pooling_config.get("pooling_mode_mean_tokens") or any(
            pooling_config.get(mode, False)
            for mode in (
                "pooling_mode_cls_token",
                "pooling_mode_max_tokens",
                "pooling_mode_mean_sqrt_len_tokens",
            )
        ):
            raise ValueError("The configured ONNX model must use mean-token pooling")

        tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        pad_token = "[PAD]"
        pad_id = tokenizer.token_to_id(pad_token)
        if pad_id is None:
            raise ValueError(f"Embedding tokenizer is missing its {pad_token} token")
        tokenizer.enable_truncation(max_length=int(sentence_config["max_seq_length"]))
        tokenizer.enable_padding(
            pad_id=pad_id,
            pad_type_id=0,
            pad_token=pad_token,
        )

        session_options = ort.SessionOptions()
        session_options.intra_op_num_threads = 1
        session_options.inter_op_num_threads = 1
        session_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        model_path = model_dir / "onnx" / "model.onnx"
        self._session = ort.InferenceSession(
            str(model_path),
            sess_options=session_options,
            providers=["CPUExecutionProvider"],
        )
        self._tokenizer = tokenizer
        self._np = np
        self._input_names = {item.name for item in self._session.get_inputs()}
        self._output_name = self._session.get_outputs()[0].name
        if not {"input_ids", "attention_mask"}.issubset(self._input_names):
            raise ValueError("The configured ONNX model has unsupported inputs")
        self._encode_lock = Lock()

    def encode(
        self,
        texts: List[str],
        batch_size: int,
        show_progress_bar: bool = False,
        convert_to_numpy: bool = True,
        normalize_embeddings: bool = True,
    ) -> np.ndarray:
        del show_progress_bar, convert_to_numpy
        vectors = []
        with self._encode_lock:
            for start in range(0, len(texts), batch_size):
                encodings = self._tokenizer.encode_batch(texts[start : start + batch_size])
                inputs = {
                    "input_ids": self._np.asarray(
                        [encoding.ids for encoding in encodings], dtype=self._np.int64
                    ),
                    "attention_mask": self._np.asarray(
                        [encoding.attention_mask for encoding in encodings],
                        dtype=self._np.int64,
                    ),
                }
                if "token_type_ids" in self._input_names:
                    inputs["token_type_ids"] = self._np.asarray(
                        [encoding.type_ids for encoding in encodings], dtype=self._np.int64
                    )

                token_embeddings = self._session.run([self._output_name], inputs)[0]
                attention_mask = inputs["attention_mask"][..., None].astype(
                    token_embeddings.dtype
                )
                pooled = (token_embeddings * attention_mask).sum(axis=1) / self._np.clip(
                    attention_mask.sum(axis=1), 1e-9, None
                )
                if normalize_embeddings:
                    pooled /= self._np.clip(
                        self._np.linalg.norm(pooled, axis=1, keepdims=True),
                        1e-12,
                        None,
                    )
                vectors.append(pooled)
        return self._np.concatenate(vectors, axis=0)


_model: _Encoder | None = None
_model_lock = Lock()
EMBEDDING_BATCH_SIZE = 8


def _create_model() -> _Encoder:
    if settings.EMBEDDING_MODEL in {
        "all-MiniLM-L6-v2",
        "sentence-transformers/all-MiniLM-L6-v2",
    }:
        return _OnnxEmbeddingModel()

    import torch
    from sentence_transformers import SentenceTransformer

    torch.set_num_threads(1)
    return SentenceTransformer(
        settings.EMBEDDING_MODEL,
        device="cpu",
        model_kwargs={"torch_dtype": torch.float16},
    )


def _process_rss_mib() -> float | None:
    try:
        with open("/proc/self/status", encoding="ascii") as status_file:
            for line in status_file:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except OSError:
        return None
    return None


def get_model() -> _Encoder:
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                started_at = time.perf_counter()
                logger.info("Loading embedding model on CPU: %s", settings.EMBEDDING_MODEL)
                try:
                    model = _create_model()
                except Exception:
                    logger.exception("Embedding model initialization failed")
                    raise
                _model = model
                elapsed = time.perf_counter() - started_at
                rss_mib = _process_rss_mib()
                if rss_mib is None:
                    logger.info("Embedding model loaded in %.2fs; RSS unavailable", elapsed)
                else:
                    logger.info(
                        "Embedding model loaded in %.2fs; process RSS %.1f MiB",
                        elapsed,
                        rss_mib,
                    )
    assert _model is not None
    return _model


def generate_embeddings(texts: List[str]) -> List[List[float]]:
    if not texts:
        return []
    model = get_model()
    vectors = model.encode(
        texts,
        batch_size=EMBEDDING_BATCH_SIZE,
        show_progress_bar=False,
        convert_to_numpy=True,
        normalize_embeddings=True,
    )
    return vectors.tolist()


def generate_single_embedding(text: str) -> List[float]:
    return generate_embeddings([text])[0]
