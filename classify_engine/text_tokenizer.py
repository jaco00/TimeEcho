"""Text tokenizer wrapper.

Uses the lightweight `tokenizers` library when the model directory contains a
tokenizer.json; falls back to transformers AutoTokenizer otherwise.
"""

import numpy as np


class TextTokenizer:
    def __init__(self, model_dir, meta):
        self.max_length = int(meta.get("max_length", 64))
        eos_id = int(meta.get("eos_token_id", 1))
        self.pad_id = int(meta.get("pad_token_id", eos_id))
        self.eos_id = eos_id
        self._backend = None
        self._mode = None

        tokenizer_file = meta.get("tokenizer_file")
        if tokenizer_file:
            path = model_dir / tokenizer_file
            if path.is_file():
                try:
                    from tokenizers import Tokenizer

                    backend = Tokenizer.from_file(str(path))
                    # tokenizers <1.0 用 enable_*；1.0 改成 truncation()/padding() 属性。
                    if hasattr(backend, "enable_truncation"):
                        backend.enable_truncation(max_length=self.max_length)
                        backend.enable_padding(
                            direction="right",
                            pad_id=self.pad_id,
                            pad_token=meta.get("pad_token", "</s>"),
                            length=self.max_length,
                        )
                    else:
                        from tokenizers import Truncation, Padding, PaddingDirection
                        backend.truncation = Truncation(max_length=self.max_length)
                        backend.padding = Padding(
                            direction=PaddingDirection.RIGHT, pad_id=self.pad_id,
                            pad_to_multiple_of=None,
                            pad_type_id=0, pad_token=meta.get("pad_token", "</s>"),
                            length=self.max_length,
                        )
                    self._backend = backend
                    self._mode = "tokenizers"
                except Exception:
                    self._backend = None
                    self._mode = None

        if self._mode is None:
            try:
                from transformers import AutoTokenizer
            except ImportError as exc:
                raise RuntimeError(
                    "No usable text tokenizer. Install `tokenizers` or `transformers`."
                ) from exc
            self._backend = AutoTokenizer.from_pretrained(
                str(model_dir), local_files_only=True
            )
            self._mode = "transformers"

    def encode(self, texts):
        texts = list(texts)
        if self._mode == "tokenizers":
            encoded = self._backend.encode_batch(texts)
            ids = np.asarray([item.ids for item in encoded], dtype=np.int64)
            mask = np.asarray([item.attention_mask for item in encoded], dtype=np.int64)
        else:
            encoded = self._backend(
                texts,
                padding="max_length",
                truncation=True,
                max_length=self.max_length,
                return_tensors="np",
            )
            ids = np.asarray(encoded["input_ids"], dtype=np.int64)
            mask = np.asarray(encoded["attention_mask"], dtype=np.int64)
        return ids, mask
