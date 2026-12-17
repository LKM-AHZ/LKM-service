"""图片尺寸和 BlurHash，按官方 DCT/base83 格式编码（woltapp/blurhash）。"""

import io
import math
from typing import Any, cast

_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~"


def _base83(value: int, length: int) -> str:
    return "".join(_ALPHABET[value // (83**i) % 83] for i in reversed(range(length)))


def _linear(value: int) -> float:
    v = value / 255
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _srgb(value: float) -> int:
    v = max(0.0, min(1.0, value))
    return int(
        (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055) * 255 + 0.5
    )


def image_metadata(raw: bytes) -> dict[str, Any]:
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(raw)) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        width, height = image.size
        image.thumbnail((32, 32))
        pixels = cast(list[tuple[int, int, int]], list(image.get_flattened_data()))
        w, h = image.size
        factors = []
        for y in range(3):
            for x in range(4):
                components = [0.0, 0.0, 0.0]
                for j in range(h):
                    for i in range(w):
                        basis = (
                            (1 if x == y == 0 else 2)
                            * math.cos(math.pi * x * i / w)
                            * math.cos(math.pi * y * j / h)
                        )
                        for c in range(3):
                            components[c] += (
                                basis * _linear(pixels[j * w + i][c]) / (w * h)
                            )
                factors.append(components)
        maximum = max(abs(v) for f in factors[1:] for v in f)
        quantized = max(0, min(82, int(maximum * 166 - 0.5)))
        scale = (quantized + 1) / 166
        r, g, b = (_srgb(v) for v in factors[0])
        encoded = (
            _base83(3 + 2 * 9, 1)
            + _base83(quantized, 1)
            + _base83((r << 16) + (g << 8) + b, 4)
        )
        for f in factors[1:]:
            channels = [
                max(
                    0,
                    min(18, int(math.copysign(math.sqrt(abs(v / scale)), v) * 9 + 9.5)),
                )
                for v in f
            ]
            encoded += _base83(
                channels[0] * 19 * 19 + channels[1] * 19 + channels[2], 2
            )
        return dict(
            width=width,
            height=height,
            ratio=width / height,
            blurhash=encoded,
            format=source.format,
            frames=getattr(source, "n_frames", 1),
        )


def probe_metadata(raw: bytes) -> dict[str, Any]:
    """ffprobe 只读本地输入，禁用网络协议并限制运行时间。"""
    import json
    import shutil
    import subprocess
    import tempfile

    from app.modules.files.processing import _limit_child_process

    binary = shutil.which("ffprobe")
    if binary is None:
        return {}
    with tempfile.NamedTemporaryFile() as source:
        source.write(raw)
        source.flush()
        result = subprocess.run(
            [
                binary,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-show_entries",
                "stream=codec_type,codec_name,width,height:format=duration",
                "-of",
                "json",
                source.name,
            ],
            capture_output=True,
            timeout=15,
            check=False,
            preexec_fn=_limit_child_process,
        )
    if result.returncode:
        return {}
    body = json.loads(result.stdout)
    metadata: dict[str, Any] = {"streams": body.get("streams", [])}
    duration = body.get("format", {}).get("duration")
    if duration is not None:
        seconds = float(duration)
        if math.isfinite(seconds) and seconds >= 0:
            metadata["duration_seconds"] = seconds
    for stream in body.get("streams", []):
        width, height = stream.get("width"), stream.get("height")
        if (
            isinstance(width, int)
            and isinstance(height, int)
            and width > 0
            and height > 0
        ):
            metadata.update(width=width, height=height, ratio=width / height)
            break
    return metadata
