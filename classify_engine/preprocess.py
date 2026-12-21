"""Image preprocessing driven entirely by the model's meta.json.

Keeps the runtime free of transformers/torchvision: all that is needed is
Pillow + numpy + onnxruntime.
"""

import numpy as np
from PIL import Image, ImageOps

from .image_formats import register_image_plugins

register_image_plugins()

_RESAMPLING = {
    "bicubic": Image.Resampling.BICUBIC,
    "bilinear": Image.Resampling.BILINEAR,
    "lanczos": Image.Resampling.LANCZOS,
    "nearest": Image.Resampling.NEAREST,
    "box": Image.Resampling.BOX,
}


def preprocess_image(path, cfg):
    """Return a (1, 3, size, size) float32 batch for one image file.

    resize_mode (meta.json -> preprocess):
      center_crop - scale by the short side, then crop the middle square (default)
      letterbox  - fit the whole image into a square with 128-grey padding, so
                   tall phone screenshots are not cropped away
      stretch    - resize to a square without preserving the aspect ratio
    """
    size = int(cfg["size"])
    mean = np.asarray(cfg.get("mean", [0.5, 0.5, 0.5]), dtype=np.float32).reshape(1, 1, 3)
    std = np.asarray(cfg.get("std", [0.5, 0.5, 0.5]), dtype=np.float32).reshape(1, 1, 3)
    resample_name = str(cfg.get("resample", "bicubic")).lower()
    resample = _RESAMPLING.get(resample_name, Image.Resampling.BICUBIC)

    mode = str(cfg.get("resize_mode") or "").lower()
    if not mode:
        # Older meta.json files only carry the center_crop boolean.
        mode = "center_crop" if cfg.get("center_crop", True) else "stretch"

    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")

    width, height = image.size
    if mode == "center_crop":
        scale = size / min(width, height)
        new_width = max(size, round(width * scale))
        new_height = max(size, round(height * scale))
        image = image.resize((new_width, new_height), resample)
        left = (new_width - size) // 2
        top = (new_height - size) // 2
        image = image.crop((left, top, left + size, top + size))
    elif mode == "letterbox":
        scale = size / max(width, height)
        new_width = min(size, max(1, round(width * scale)))
        new_height = min(size, max(1, round(height * scale)))
        resized = image.resize((new_width, new_height), resample)
        canvas = Image.new("RGB", (size, size), (128, 128, 128))
        canvas.paste(resized, ((size - new_width) // 2, (size - new_height) // 2))
        image = canvas
    elif mode == "stretch":
        image = image.resize((size, size), resample)
    else:
        raise ValueError(f"Unsupported resize_mode in meta.json: {mode!r}")

    pixels = np.asarray(image, dtype=np.float32) / 255.0
    pixels = (pixels - mean) / std
    batch = np.transpose(pixels, (2, 0, 1))[None, ...]
    return np.ascontiguousarray(batch, dtype=np.float32)
