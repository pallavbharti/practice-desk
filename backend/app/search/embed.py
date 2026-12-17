"""Local sentence embeddings (all-MiniLM-L6-v2, int8 ONNX, CPU). No API key and no network at run time."""
import threading
import numpy as np
from .. import config

MODEL_NAME = "all-MiniLM-L6-v2-int8"
_lock, _state = threading.Lock(), {}


def _load():
    with _lock:
        if "s" not in _state:
            import onnxruntime as ort
            from tokenizers import Tokenizer
            o = ort.SessionOptions()
            o.intra_op_num_threads = 2
            _state["s"] = ort.InferenceSession(str(config.MODEL_DIR / "minilm-int8.onnx"), o, providers=["CPUExecutionProvider"])
            t = Tokenizer.from_file(str(config.MODEL_DIR / "tokenizer.json"))
            t.enable_truncation(256)
            t.enable_padding()
            _state["t"] = t
    return _state["s"], _state["t"]


def embed(texts, batch=32):
    s, tok = _load()
    names = {i.name for i in s.get_inputs()}
    out = []
    for i in range(0, len(texts), batch):
        enc = tok.encode_batch(texts[i:i + batch])
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        h = s.run(None, {k: v for k, v in feed.items() if k in names})[0]
        if h.ndim == 3:
            m = mask[..., None]
            h = (h * m).sum(1) / m.sum(1)
        out.append(h / np.linalg.norm(h, axis=1, keepdims=True))
    return np.vstack(out).astype(np.float32) if out else np.zeros((0, 384), np.float32)


def to_pg(v):
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"
