"""Local ONNX text classifier shared by the injection and toxicity rails (D-0113, D-0116).
Weights come from the Hugging Face cache (baked into the image, NFR-GRD-04); nothing is
downloaded at runtime when `HF_HUB_OFFLINE=1`."""

import asyncio
import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

MAX_TOKENS = 512
# Long text is split into overlapping windows; any window over threshold flags the text.
WINDOW_STRIDE = 64


def model_dir(repo_id: str, subfolder: str = "") -> Path:
    from huggingface_hub import snapshot_download

    prefix = f"{subfolder}/" if subfolder else ""
    # Only the full-precision graph, its config and tokenizer (repos also ship quantized/torch).
    patterns = [f"{prefix}*.json", f"{prefix}*.model", f"{prefix}model.onnx"]
    root = Path(snapshot_download(repo_id, allow_patterns=patterns))
    return root / subfolder if subfolder else root


_Loaded = tuple[Any, Any, list[str], bool]  # tokenizer, session, labels, multi-label
# One copy of each model per process, shared by every adapter instance.
BATCH_WINDOWS = 16
_CACHE: dict[tuple[str, str], _Loaded] = {}
_CACHE_LOCK = threading.Lock()


class OnnxTextClassifier:
    """Loads on `warm_up` (main.py awaits it before serving); inference runs in a thread."""

    def __init__(self, repo_id: str, subfolder: str = "") -> None:
        self._key = (repo_id, subfolder)

    def _get(self) -> _Loaded:
        with _CACHE_LOCK:
            if self._key not in _CACHE:
                import onnxruntime as ort  # type: ignore[import-untyped]
                from tokenizers import Tokenizer

                path = model_dir(*self._key)
                config = json.loads((path / "config.json").read_text())
                labels = [config["id2label"][str(i)] for i in range(len(config["id2label"]))]
                multi = config.get("problem_type") == "multi_label_classification"
                tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
                tokenizer.enable_truncation(max_length=MAX_TOKENS, stride=WINDOW_STRIDE)
                session = ort.InferenceSession(
                    str(path / "model.onnx"), providers=["CPUExecutionProvider"]
                )
                _CACHE[self._key] = (tokenizer, session, labels, multi)
            return _CACHE[self._key]

    def warm_up(self) -> None:
        self._get()

    def _scores_sync(self, texts: Sequence[str]) -> list[dict[str, float]]:
        tokenizer, session, labels, multi = self._get()
        windows: list[Any] = []
        owner: list[int] = []
        for i, enc in enumerate(tokenizer.encode_batch(list(texts))):
            for part in [enc, *enc.overflowing]:
                windows.append(part)
                owner.append(i)
        out: list[dict[str, float]] = [dict.fromkeys(labels, 0.0) for _ in texts]
        if not windows:
            return out
        # A long document has thousands of windows: run them in fixed batches so memory stays
        # bounded (one batch of all windows can exhaust the worker).
        parts = []
        for start in range(0, len(windows), BATCH_WINDOWS):
            batch = windows[start : start + BATCH_WINDOWS]
            width = max(len(w.ids) for w in batch)
            ids = np.array([w.ids + [0] * (width - len(w.ids)) for w in batch], dtype=np.int64)
            mask = np.array(
                [w.attention_mask + [0] * (width - len(w.ids)) for w in batch], dtype=np.int64
            )
            parts.append(session.run(["logits"], {"input_ids": ids, "attention_mask": mask})[0])
        logits = np.concatenate(parts)
        if multi:
            probs = 1.0 / (1.0 + np.exp(-logits))
        else:
            shifted = np.exp(logits - logits.max(axis=1, keepdims=True))
            probs = shifted / shifted.sum(axis=1, keepdims=True)
        for row, i in zip(probs, owner, strict=True):
            for label, p in zip(labels, row, strict=True):
                out[i][label] = max(out[i][label], float(p))
        return out

    async def scores(self, texts: Sequence[str]) -> list[dict[str, float]]:
        """Per text, each label's highest probability over its windows."""
        return await asyncio.to_thread(self._scores_sync, texts)
