"""LoRA and base-model files for tests, from recorded tensor tables.

`fixtures/headers` holds the tensor names, types and shapes of real files
(LoRAs from Civitai, the catalog's base models), never their weights.
Files are rebuilt from them with zeros, LoRAs at rank one so they stay
small; a base model's tensors become one element each, since only their
names matter to a fit.
"""

import gzip
import json
import math
import pathlib
import struct

from app import tensors

_HEADERS = pathlib.Path(__file__).parent / "fixtures" / "headers"
_BYTES = {"F32": 4, "F16": 2, "BF16": 2}
# ggml type numbers of the recorded GGUF tables, as safetensors dtypes.
_GGML = {0: "F32", 1: "F16", 30: "BF16"}


def table(name: str) -> dict[str, tuple[str, list[int]]]:
    """A recorded tensor table: name to (dtype, shape)."""
    data = json.loads(
        gzip.decompress((_HEADERS / f"{name}.json.gz").read_bytes())
    )
    return {
        key: (str(dtype), shape)
        for key, (dtype, shape) in data["tensors"].items()
    }


def header(name: str) -> tensors.Header:
    """A recorded table as `tensors.read` would give it."""
    found = {}
    for key, (dtype, shape) in table(name).items():
        size = _BYTES.get(
            _GGML.get(int(dtype), "F16") if dtype.isdigit() else dtype, 1
        )
        found[key] = tensors.Tensor(
            dtype, tuple(shape), math.prod(shape) * size
        )
    return tensors.Header("safetensors", found, {})


def safetensors(entries: dict[str, tuple[str, list[int]]]) -> bytes:
    """A safetensors file of zeros with these tensors."""
    head: dict = {}
    offset = 0
    for key, (dtype, shape) in entries.items():
        size = math.prod(shape) * _BYTES[dtype]
        head[key] = {
            "dtype": dtype,
            "shape": shape,
            "data_offsets": [offset, offset + size],
        }
        offset += size
    raw = json.dumps(head).encode()
    return struct.pack("<Q", len(raw)) + raw + bytes(offset)


def lora(name: str) -> bytes:
    """A recorded LoRA's file, at rank one."""
    entries = {}
    for key, (dtype, recorded) in table(name).items():
        shape = list(recorded)
        if len(shape) > 1 and ("lora_down" in key or "lora_A" in key):
            shape[0] = 1
        elif len(shape) > 1 and ("lora_up" in key or "lora_B" in key):
            shape[1] = 1
        entries[key] = ("F16" if dtype == "BF16" else dtype, shape)
    return safetensors(entries)


def base(name: str) -> bytes:
    """A recorded base model's file, one element per tensor."""
    return safetensors({key: ("F16", [1]) for key in table(name)})


def checkpoint(name: str) -> bytes:
    """A recorded checkpoint's file, its tensors empty but their widths.

    Each matrix keeps every dimension but its first, which becomes 0: what
    `checkpoint.detect` reads of a tensor is its second.
    """
    return safetensors(
        {
            key: ("F16", [0, *shape[1:]] if len(shape) > 1 else [1])
            for key, (_, shape) in table(name).items()
        }
    )
