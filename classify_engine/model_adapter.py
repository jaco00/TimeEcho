"""Unified, model-agnostic ONNX dual-encoder adapter.

The rest of the program never needs to know whether the underlying checkpoint
is a Hugging Face SigLIP or an open_clip SigLIP2 model. All architecture
details live in models/<name>/meta.json.
"""

import json
from pathlib import Path

import numpy as np
import onnxruntime as ort

from .preprocess import preprocess_image
from .text_tokenizer import TextTokenizer


def l2_normalize(vectors):
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim == 1:
        vectors = vectors.reshape(1, -1)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return np.ascontiguousarray(vectors / np.maximum(norms, 1e-12), dtype=np.float32)


class OnnxEmbeddingAdapter:
    def __init__(self, model_dir, batch_size=16, threads=0):
        self.model_dir = Path(model_dir)
        meta_path = self.model_dir / "meta.json"
        if not meta_path.is_file():
            raise FileNotFoundError(
                f"Missing {meta_path}. Run export_model.py to build the model first."
            )
        with open(meta_path, "r", encoding="utf-8") as handle:
            self.meta = json.load(handle)

        image_path = self.model_dir / self.meta.get("image_model", "image_encoder.onnx")
        text_path = self.model_dir / self.meta.get("text_model", "text_encoder.onnx")
        for path in (image_path, text_path):
            if not path.is_file():
                raise FileNotFoundError(f"Missing model file: {path}")

        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.intra_op_num_threads = int(threads or 0)
        options.inter_op_num_threads = 1

        self.image_session = ort.InferenceSession(
            str(image_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.text_session = ort.InferenceSession(
            str(text_path), sess_options=options, providers=["CPUExecutionProvider"]
        )

        self.image_input = self.meta.get("image_input", "pixel_values")
        self.image_output = self.meta.get("image_output", "image_embeds")
        self.text_inputs = self.meta.get("text_inputs", ["input_ids", "attention_mask"])
        self.text_output = self.meta.get("text_output", "text_embeds")
        self.text_id_dtype = np.int32 if str(self.meta.get("text_input_dtype", "int64")).lower() in ("int32", "int") else np.int64
        self.batch_size = max(1, int(batch_size))
        # 现成 Immich 导出是静态 batch=1；本项目原导出支持动态 batch。
        # 探测输入第 0 维：固定为 1 时逐条推理，否则按 batch_size 批量推理。
        self.image_static1 = self._is_static1(self.image_session.get_inputs()[0])
        self.text_static1 = self._is_static1(self.text_session.get_inputs()[0])
        self.preprocess_cfg = self.meta["preprocess"]
        self.tokenizer = TextTokenizer(self.model_dir, self.meta)
        self.dim = int(self.meta.get("embedding_dim", 0))
        self.logit_scale = float(self.meta.get("logit_scale", 1.0))
        self.logit_bias = float(self.meta.get("logit_bias", 0.0))

    @staticmethod
    def _is_static1(tensor) -> bool:
        try:
            d0 = tensor.shape[0]
            return isinstance(d0, int) and d0 == 1
        except Exception:
            return False

    @property
    def name(self):
        return self.meta.get("source_model_id", self.model_dir.name)

    def encode_texts(self, texts):
        ids, mask = self.tokenizer.encode(texts)
        if self.text_static1:
            # 静态 batch=1：逐条推理
            out = []
            for i in range(len(ids)):
                feeds = {}
                for name in self.text_inputs:
                    if name in ("input_ids", "input", "text"):
                        feeds[name] = ids[i:i + 1].astype(self.text_id_dtype, copy=False)
                    elif name == "attention_mask":
                        feeds[name] = mask[i:i + 1]
                    else:
                        raise ValueError(f"Unsupported text input name in meta.json: {name}")
                out.append(self.text_session.run([self.text_output], feeds)[0][0])
            return l2_normalize(np.stack(out, axis=0))
        feeds = {}
        for name in self.text_inputs:
            # 本项目原导出用 "input_ids"(int64) + 可选 "attention_mask"。
            if name in ("input_ids", "input", "text"):
                feeds[name] = ids.astype(self.text_id_dtype, copy=False)
            elif name == "attention_mask":
                feeds[name] = mask
            else:
                raise ValueError(f"Unsupported text input name in meta.json: {name}")
        embeddings = self.text_session.run([self.text_output], feeds)[0]
        return l2_normalize(embeddings)

    def encode_images(self, paths):
        """Encode image paths in batches.

        Returns (embeddings, ok, errors) where errors maps the original path
        index to a short error message. One bad image never aborts the batch.
        """
        columns = self.dim or 1
        embeddings = np.zeros((len(paths), columns), dtype=np.float32)
        ok = np.zeros(len(paths), dtype=bool)
        errors = {}

        # 静态 batch=1 模型一次只能喂一张；动态模型按 batch_size 批量喂。
        step = 1 if self.image_static1 else self.batch_size
        for start in range(0, len(paths), step):
            chunk = paths[start : start + step]
            prepared = []
            for offset, path in enumerate(chunk):
                try:
                    prepared.append((start + offset, preprocess_image(path, self.preprocess_cfg)))
                except Exception as exc:
                    errors[start + offset] = str(exc)[:200]

            if not prepared:
                continue

            pixel_values = np.concatenate([item[1] for item in prepared], axis=0)
            try:
                output = self.image_session.run(
                    [self.image_output], {self.image_input: pixel_values}
                )[0]
            except Exception as exc:
                for index, _ in prepared:
                    errors[index] = f"ONNX inference error: {str(exc)[:160]}"
                continue

            vectors = l2_normalize(output)
            for (index, _), vector in zip(prepared, vectors):
                embeddings[index] = vector
                ok[index] = True

        if self.dim and embeddings.shape[1] != self.dim:
            self.dim = embeddings.shape[1]
        return embeddings, ok, errors
