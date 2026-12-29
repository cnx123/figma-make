"""Windows DirectML GPU 向量化加速 (bge-small-zh-v1.5).

安装 ``onnxruntime-directml`` 后自动启用:
1. 首次运行从本地 ``model_optimized.onnx`` 生成 ``model_dml_fp16.onnx``:
   - 权重转 FP16, 保留 FP32 输入/输出 (与原模型余弦相似度 > 0.99999);
   - 图输出改为只返回 CLS 向量 ``[batch, 512]``, 不再把整段 ``[batch, seq, 512]``
     的隐藏状态拷回 CPU (拷贝量降低一个数量级, 实测再提速约 30%).
2. 固定 64 行一批 + 序列长度按 32 token 对齐分桶: DirectML 按输入 shape 缓存已编译图,
   固定 shape 后不再每个批次重复编译.
3. 片段按真实 token 长度排序分窗 (默认 4096 片段/窗) 降低 padding, 输出按原顺序返回.

该模块只在 DML 可用时使用; 不可用或转换失败时由 knowledge_base 回退到
fastembed DirectML / CPU 路径.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

logger = logging.getLogger("server.knowledge")

DML_MODEL_FILENAME = "model_dml_fp16.onnx"
DML_MODEL_META_FILENAME = "model_dml_fp16.meta.json"
DML_MODEL_VERSION = 1
# 实测 (RX 9070 XT, 4096 真实片段): 固定 64 行 + 32 token 对齐 + 4096 片段/窗 最快
# (rows=64 比 32 少一半 session.run 调用; 32 对齐比 64 少 padding, 约 1276~1343 片段/s)
DML_BATCH_ROWS = 64
DML_BUCKET_SIZE = 32
DML_MAX_TOKENS = 512
DML_WINDOW_SIZE = 4096


def build_dml_fp16_model(model_dir: Path, force: bool = False) -> Path:
    """生成/复用 DirectML 专用 FP16 + CLS-only ONNX 模型 (原子写入缓存目录)."""
    source = model_dir / "model_optimized.onnx"
    target = model_dir / DML_MODEL_FILENAME
    meta_path = model_dir / DML_MODEL_META_FILENAME
    if not source.exists():
        raise FileNotFoundError(f"缺少基础向量模型: {source}")
    if not force and target.exists() and target.stat().st_size > 0 and meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            stat = source.stat()
            if (
                meta.get("version") == DML_MODEL_VERSION
                and meta.get("sourceSize") == stat.st_size
                and meta.get("sourceMtimeNs") == stat.st_mtime_ns
            ):
                return target
        except Exception:  # noqa: BLE001
            pass

    try:
        import onnx
        from onnx import helper, numpy_helper
        from onnxconverter_common import float16
    except Exception as error:  # noqa: BLE001
        raise RuntimeError(
            "DirectML FP16 加速需要 onnx 与 onnxconverter-common, 请安装 requirements-gpu-windows.txt"
        ) from error

    started = time.perf_counter()
    model = onnx.load(str(source))
    graph = model.graph
    if not graph.output:
        raise RuntimeError("基础向量模型没有输出节点")
    old_output = graph.output[0]
    hidden_size = 0
    try:
        dims = old_output.type.tensor_type.shape.dim
        if dims and dims[-1].dim_value:
            hidden_size = int(dims[-1].dim_value)
    except Exception:  # noqa: BLE001
        hidden_size = 0
    if hidden_size <= 0:
        try:
            config = json.loads((model_dir / "config.json").read_text(encoding="utf-8"))
            hidden_size = int(config.get("hidden_size") or 512)
        except Exception:  # noqa: BLE001
            hidden_size = 512

    # 清理初始值里可能已经存在的同名项, 避免重复 initializer
    new_inits = [
        numpy_helper.from_array(np.array([0], dtype=np.int64), "kb_cls_starts"),
        numpy_helper.from_array(np.array([1], dtype=np.int64), "kb_cls_ends"),
        numpy_helper.from_array(np.array([1], dtype=np.int64), "kb_cls_axes"),
        numpy_helper.from_array(np.array([-1, hidden_size], dtype=np.int64), "kb_cls_shape"),
    ]
    existing_init_names = {init.name for init in graph.initializer}
    for init in new_inits:
        if init.name not in existing_init_names:
            graph.initializer.append(init)
    graph.node.append(helper.make_node(
        "Slice", [old_output.name, "kb_cls_starts", "kb_cls_ends", "kb_cls_axes"], ["kb_cls_slice"]
    ))
    graph.node.append(helper.make_node(
        "Reshape", ["kb_cls_slice", "kb_cls_shape"], ["kb_cls_embedding"]
    ))
    del graph.output[:]
    graph.output.append(helper.make_tensor_value_info(
        "kb_cls_embedding", onnx.TensorProto.FLOAT, ["batch_size", hidden_size]
    ))
    # 去掉可能悬空的旧输出节点引用后做 FP16 转换 (I/O 保持 FP32, 应用层无需关心 FP16 细节)
    model16 = float16.convert_float_to_float16(model, keep_io_types=True, disable_shape_infer=True)

    tmp_path = target.with_name(f"{target.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        onnx.save(model16, str(tmp_path))
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    stat = source.stat()
    meta_path.write_text(json.dumps({
        "version": DML_MODEL_VERSION,
        "sourceSize": stat.st_size,
        "sourceMtimeNs": stat.st_mtime_ns,
        "hiddenSize": hidden_size,
        "builtAt": int(time.time() * 1000),
    }, ensure_ascii=False), encoding="utf-8")
    logger.info(
        "[Knowledge] 已生成 DirectML FP16 加速模型 %s (%.1fMB, 仅输出 CLS 向量, 耗时 %.1fs)",
        target.name, target.stat().st_size / 1e6, time.perf_counter() - started,
    )
    return target


class DmlFp16Embedder:
    """DirectML + FP16 + CLS-only 的 bge-small-zh-v1.5 推理器."""

    def __init__(self, model_dir: Path, hidden_size: int = 512) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.model_dir = Path(model_dir)
        self.dim = hidden_size
        self._lock = threading.Lock()
        self._model_path = build_dml_fp16_model(self.model_dir)
        self._tokenizer = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=DML_MAX_TOKENS)
        so = ort.SessionOptions()
        so.enable_mem_pattern = False
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        try:
            self._session = ort.InferenceSession(
                str(self._model_path),
                providers=[("DmlExecutionProvider", {"performance_preference": "high_performance"})],
                sess_options=so,
            )
        except Exception:  # noqa: BLE001
            # 旧版 DirectML EP 不认识 performance_preference 时回退默认 provider 选项
            self._session = ort.InferenceSession(
                str(self._model_path),
                providers=["DmlExecutionProvider"],
                sess_options=so,
            )
        active = self._session.get_providers()
        if "DmlExecutionProvider" not in active:
            raise RuntimeError(f"DirectML 未生效, 当前 providers={active}")
        self.providers = active
        self._input_names = {item.name for item in self._session.get_inputs()}
        self._out_dim = hidden_size

    def _encode_texts(self, texts: list[str]) -> list[Any]:
        """一次性编码整窗文本 (tokenizers 内部并行), 避免先测长度再重编码一遍."""
        encodings: list[Any] = []
        for start in range(0, len(texts), 512):
            encodings.extend(self._tokenizer.encode_batch_fast(texts[start:start + 512]))
        return encodings

    def _embed_encodings_locked(self, encodings: list[Any], rows: int) -> np.ndarray:
        """调用方需已持有 self._lock. 入参为已编码的 token 序列, 返回归一化向量."""
        count = len(encodings)
        lengths = [len(enc.ids) for enc in encodings]
        width = min(
            DML_MAX_TOKENS,
            max(DML_BUCKET_SIZE, ((max(lengths) + DML_BUCKET_SIZE - 1) // DML_BUCKET_SIZE) * DML_BUCKET_SIZE),
        )
        # 固定 rows 行, 末尾不足用 0 行补齐, 让 DirectML 只看到有限个固定 shape
        ids = np.zeros((rows, width), dtype=np.int64)
        mask = np.zeros((rows, width), dtype=np.int64)
        for row, enc in enumerate(encodings):
            length = len(enc.ids)
            ids[row, :length] = enc.ids
            mask[row, :length] = 1
        feed: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._input_names:
            feed["token_type_ids"] = np.zeros((rows, width), dtype=np.int64)
        outputs = self._session.run(None, feed)
        hidden = np.asarray(outputs[0], dtype=np.float32)
        if hidden.ndim == 3:
            hidden = hidden[:, 0, :]
        hidden = hidden[:count]
        norms = np.linalg.norm(hidden, axis=1, keepdims=True)
        hidden = hidden / np.maximum(norms, 1e-12)
        return np.ascontiguousarray(hidden, dtype=np.float32)

    def _embed_window(
        self,
        texts: list[str],
        progress_cb: Callable[[int], None] | None = None,
    ) -> np.ndarray:
        count = len(texts)
        if count == 0:
            return np.zeros((0, self.dim), dtype=np.float32)
        encodings = self._encode_texts(texts)
        lengths = [len(enc.ids) for enc in encodings]
        order = sorted(range(count), key=lengths.__getitem__)
        vectors = np.empty((count, self.dim), dtype=np.float32)
        done = 0
        for start in range(0, count, DML_BATCH_ROWS):
            indexes = order[start:start + DML_BATCH_ROWS]
            batch_encodings = [encodings[i] for i in indexes]
            with self._lock:
                batch_vectors = self._embed_encodings_locked(batch_encodings, DML_BATCH_ROWS)
            vectors[indexes] = batch_vectors
            done += len(indexes)
            if progress_cb is not None:
                progress_cb(done)
        return vectors

    def iter_windows(
        self,
        texts: list[str],
        window_size: int = DML_WINDOW_SIZE,
        progress_cb: Callable[[int], None] | None = None,
    ) -> Iterator[tuple[int, np.ndarray]]:
        """分窗向量化并 yield (起始下标, 按原顺序排列的向量矩阵)."""
        total = len(texts)
        for window_start in range(0, total, window_size):
            window = texts[window_start:window_start + window_size]
            callback = None
            if progress_cb is not None:
                callback = lambda done, base=window_start: progress_cb(base + done)  # noqa: E731
            yield window_start, self._embed_window(window, callback)

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return self._embed_window(list(texts))

    def embed_query(self, text: str) -> list[float]:
        encodings = self._encode_texts([text])
        with self._lock:
            vector = self._embed_encodings_locked(encodings, rows=1)
        return vector[0].tolist()