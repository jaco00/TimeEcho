"""Register optional Pillow plugins for HEIC/AVIF/JXL support.

The packages are declared in requirements-runtime.txt, but Pillow does not
auto-load all of them. Without this module, HEIC/JXL files are reported as
"cannot identify image file" even though the plugins are installed.
"""

import logging

_LOGGER = logging.getLogger(__name__)
_REGISTERED = False


def register_image_plugins():
    """Register installed format plugins once, tolerating missing packages."""
    global _REGISTERED
    if _REGISTERED:
        return

    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        _LOGGER.debug("pillow-heif not installed; HEIC files will be skipped")
    except Exception as exc:  # pragma: no cover - depends on native libs
        _LOGGER.warning("Failed to register HEIF decoder: %s", exc)

    for module_name in ("pillow_avif", "pillow_jxl"):
        try:
            __import__(module_name)
        except ImportError:
            _LOGGER.debug("%s not installed; that format will be skipped", module_name)
        except Exception as exc:  # pragma: no cover
            _LOGGER.warning("Failed to register %s decoder: %s", module_name, exc)

    _REGISTERED = True
