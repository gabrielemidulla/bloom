"""Reads and checks the tensor table of a safetensors or GGUF file.

Only the header is read, never the weights, and no engine opens a file
from outside Bloom's catalog before it passes here. A safetensors header is
bounded JSON whose tensors have known dtypes and fill the file exactly,
without overlapping; a GGUF table is bounded and its tensors lie inside
the file. Pickle files (`.ckpt`, `.pt`) are never read.
"""

import dataclasses
import json
import math
import pathlib
import struct
from typing import BinaryIO, Literal

# Past any model's header: a checkpoint's is a few MB.
MAX_HEADER = 64 * 1024 * 1024
_MAX_TENSORS = 100_000
_MAX_STRING = 64 * 1024
_MAX_ARRAY = 1_000_000
_MAX_DIMS = 8

# Bytes per element of each safetensors dtype.
_SAFETENSORS = {
    "F64": 8,
    "F32": 4,
    "F16": 2,
    "BF16": 2,
    "F8_E4M3": 1,
    "F8_E5M2": 1,
    "I64": 8,
    "I32": 4,
    "I16": 2,
    "I8": 1,
    "U8": 1,
    "BOOL": 1,
}
# ggml types: (elements per block, bytes per block).
_GGML = {
    0: (1, 4),  # F32
    1: (1, 2),  # F16
    2: (32, 18),  # Q4_0
    3: (32, 20),  # Q4_1
    6: (32, 22),  # Q5_0
    7: (32, 24),  # Q5_1
    8: (32, 34),  # Q8_0
    9: (32, 36),  # Q8_1
    10: (256, 84),  # Q2_K
    11: (256, 110),  # Q3_K
    12: (256, 144),  # Q4_K
    13: (256, 176),  # Q5_K
    14: (256, 210),  # Q6_K
    15: (256, 292),  # Q8_K
    24: (1, 1),  # I8
    25: (1, 2),  # I16
    26: (1, 4),  # I32
    27: (1, 8),  # I64
    28: (1, 8),  # F64
    30: (1, 2),  # BF16
}
_GGUF_SCALARS = {
    0: "B",
    1: "b",
    2: "H",
    3: "h",
    4: "I",
    5: "i",
    6: "f",
    7: "?",
    10: "Q",
    11: "q",
    12: "d",
}


_LENGTH_BYTES = 8  # A safetensors file starts with its header's length.
# Offsets and sizes fit in 64 bits, which is 20 digits.
_MAX_DIGITS = 20
_GGUF_STRING = 8
_GGUF_ARRAY = 9


class InvalidFileError(Exception):
    """The file is not a well-formed safetensors or GGUF file."""


@dataclasses.dataclass(frozen=True)
class Tensor:
    """One tensor of a file.

    Attributes:
        dtype: Its type, as the file names it.
        shape: Its dimensions, as the file lists them.
        nbytes: What it takes in the file.
    """

    dtype: str
    shape: tuple[int, ...]
    nbytes: int


@dataclasses.dataclass(frozen=True)
class Header:
    """A file's tensor table.

    Attributes:
        format: `safetensors` or `gguf`.
        tensors: Its tensors, by name.
        metadata: Its own key-value pairs, as strings.
    """

    format: Literal["safetensors", "gguf"]
    tensors: dict[str, Tensor]
    metadata: dict[str, str]


# GGUF's block-quantized types: those whose block holds many elements.
_GGML_QUANTIZED = frozenset(
    str(kind) for kind, (elements, _) in _GGML.items() if elements > 1
)


def quantized(tensor: Tensor) -> bool:
    """Whether a tensor is stored in a type `sd-server` cannot merge into.

    GGUF's block-quantized types, and fp8 E5M2, which `sd-server` at the
    pin never writes a merged sum back to. fp8 E4M3 depends on the GPU's
    backend, so it counts as merging: the costlier guess.
    """
    return tensor.dtype in _GGML_QUANTIZED or tensor.dtype == "F8_E5M2"


def read(path: pathlib.Path) -> Header:
    """Reads and checks a file's tensor table.

    Raises:
        InvalidFileError: It is neither a well-formed safetensors file nor a
            GGUF file, or its table does not match its size.
    """
    size = path.stat().st_size
    with path.open("rb") as file:
        start = file.read(4)
        file.seek(0)
        if start == b"GGUF":
            return _gguf(file, size)
        return _safetensors(file, size)


def _safetensors(file: BinaryIO, size: int) -> Header:
    raw = file.read(_LENGTH_BYTES)
    if len(raw) != _LENGTH_BYTES:
        raise InvalidFileError("too short to be a safetensors file")
    (length,) = struct.unpack("<Q", raw)
    if not 0 < length <= min(MAX_HEADER, size - _LENGTH_BYTES):
        raise InvalidFileError("its header has an impossible length")
    try:
        table = json.loads(
            file.read(length),
            object_pairs_hook=_unique,
            parse_int=_small_int,
        )
    # A header is anyone's upload: deep nesting and huge numbers are
    # refused as files, never raised past the caller.
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise InvalidFileError("its header is not JSON") from error
    if not isinstance(table, dict) or len(table) > _MAX_TENSORS:
        raise InvalidFileError("its header is not a table of tensors")
    metadata = table.pop("__metadata__", None) or {}
    if not isinstance(metadata, dict) or any(
        isinstance(value, (dict, list)) for value in metadata.values()
    ):
        raise InvalidFileError("its metadata is not a table of words")
    found: dict[str, Tensor] = {}
    spans: list[tuple[int, int]] = []
    for name, entry in table.items():
        found[name], span = _safetensor(name, entry)
        spans.append(span)
    spans.sort()
    position = 0
    for begin, end in spans:
        if begin != position:
            raise InvalidFileError("its tensors overlap or leave gaps")
        position = end
    if _LENGTH_BYTES + length + position != size:
        raise InvalidFileError("its tensors do not add up to its size")
    return Header(
        "safetensors", found, {str(k): str(v) for k, v in metadata.items()}
    )


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """A JSON object; a name twice is refused, as readers may differ."""
    table = dict(pairs)
    if len(table) != len(pairs):
        raise InvalidFileError("its header names a tensor twice")
    return table


def _small_int(digits: str) -> int:
    if len(digits.lstrip("-")) > _MAX_DIGITS:
        raise InvalidFileError("its header has an impossible number")
    return int(digits)


def _safetensor(name: str, entry: dict) -> tuple[Tensor, tuple[int, int]]:
    """One tensor of a safetensors header, and the bytes it spans.

    `entry` is as the file has it, so possibly not a table at all.
    """
    try:
        dtype, shape = entry["dtype"], tuple(entry["shape"])
        begin, end = entry["data_offsets"]
    except (TypeError, KeyError, ValueError) as error:
        raise InvalidFileError(f"tensor {name!r} is malformed") from error
    if dtype not in _SAFETENSORS:
        raise InvalidFileError(f"tensor {name!r} has an unknown dtype")
    if not all(isinstance(d, int) and d >= 0 for d in shape) or not (
        isinstance(begin, int) and isinstance(end, int) and 0 <= begin <= end
    ):
        raise InvalidFileError(f"tensor {name!r} has an impossible shape")
    nbytes = math.prod(shape) * _SAFETENSORS[dtype]
    if end - begin != nbytes:
        raise InvalidFileError(f"tensor {name!r} does not fill its bytes")
    return Tensor(dtype, shape, nbytes), (begin, end)


class _Reader:
    """Reads a GGUF table, refusing anything past its bounds."""

    def __init__(self, file: BinaryIO, size: int) -> None:
        self._file = file
        self._size = size
        self.read_bytes = 0

    def take(self, count: int) -> bytes:
        self.read_bytes += count
        if self.read_bytes > min(MAX_HEADER, self._size):
            raise InvalidFileError("its table runs past its bounds")
        data = self._file.read(count)
        if len(data) != count:
            raise InvalidFileError("it ends inside its table")
        return data

    def scalar(self, fmt: str) -> int | float | bool:
        return struct.unpack("<" + fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        length = int(self.scalar("Q"))
        if length > _MAX_STRING:
            raise InvalidFileError("it has an impossibly long string")
        return self.take(length).decode("utf-8", "replace")

    def value(self, kind: int, depth: int = 0) -> object:
        if kind == _GGUF_STRING:
            return self.string()
        if kind == _GGUF_ARRAY:
            if depth:
                raise InvalidFileError("it nests arrays")
            inner, count = int(self.scalar("I")), int(self.scalar("Q"))
            if count > _MAX_ARRAY:
                raise InvalidFileError("it has an impossibly long array")
            return [self.value(inner, depth + 1) for _ in range(count)]
        if kind not in _GGUF_SCALARS:
            raise InvalidFileError(f"it has a value of unknown type {kind}")
        return self.scalar(_GGUF_SCALARS[kind])


def _gguf(file: BinaryIO, size: int) -> Header:
    reader = _Reader(file, size)
    reader.take(4)
    version = reader.scalar("I")
    if version not in (2, 3):
        raise InvalidFileError(f"it is GGUF version {version}, not 2 or 3")
    count, pairs = int(reader.scalar("Q")), int(reader.scalar("Q"))
    if count > _MAX_TENSORS or pairs > _MAX_TENSORS:
        raise InvalidFileError("its table is impossibly long")
    metadata: dict[str, str] = {}
    alignment = 32
    for _ in range(pairs):
        key = reader.string()
        value = reader.value(int(reader.scalar("I")))
        if key == "general.alignment" and isinstance(value, int) and value:
            alignment = value
        if not isinstance(value, list):
            metadata[key] = str(value)
    found: dict[str, Tensor] = {}
    ends = []
    for _ in range(count):
        name = reader.string()
        dims = int(reader.scalar("I"))
        if dims > _MAX_DIMS:
            raise InvalidFileError(f"tensor {name!r} has too many dimensions")
        shape = tuple(int(reader.scalar("Q")) for _ in range(dims))
        kind = int(reader.scalar("I"))
        offset = int(reader.scalar("Q"))
        if kind not in _GGML:
            raise InvalidFileError(
                f"tensor {name!r} has an unknown type {kind}"
            )
        block, block_bytes = _GGML[kind]
        elements = math.prod(shape)
        if elements % block:
            raise InvalidFileError(f"tensor {name!r} does not fill its blocks")
        nbytes = elements // block * block_bytes
        found[name] = Tensor(str(kind), shape, nbytes)
        ends.append(offset + nbytes)
    data_start = -(-reader.read_bytes // alignment) * alignment
    if ends and data_start + max(ends) > size:
        raise InvalidFileError("its tensors run past its end")
    return Header("gguf", found, metadata)
