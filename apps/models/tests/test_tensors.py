"""Tests of reading and checking a file's tensor table."""

import json
import pathlib
import struct

import pytest

from app import tensors
from tests import loras


def _write(tmp_path: pathlib.Path, content: bytes) -> pathlib.Path:
    path = tmp_path / "file"
    path.write_bytes(content)
    return path


def _raw(head: dict, data: bytes) -> bytes:
    raw = json.dumps(head).encode()
    return struct.pack("<Q", len(raw)) + raw + data


def _header(raw: bytes, data: bytes = b"") -> bytes:
    return struct.pack("<Q", len(raw)) + raw + data


def test_reads_a_safetensors_table(tmp_path: pathlib.Path) -> None:
    content = loras.safetensors({"a": ("F16", [2, 3]), "b": ("F32", [])})

    header = tensors.read(_write(tmp_path, content))

    assert header.format == "safetensors"
    assert header.tensors["a"] == tensors.Tensor("F16", (2, 3), 12)
    assert header.tensors["b"].nbytes == 4


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\x80\x02}q\x00 a pickle",
        _raw(
            {"a": {"dtype": "F16", "shape": [2], "data_offsets": [0, 4]}}, b""
        ),
        # Its tensors overlap.
        _raw(
            {
                "a": {"dtype": "F16", "shape": [2], "data_offsets": [0, 4]},
                "b": {"dtype": "F16", "shape": [2], "data_offsets": [2, 6]},
            },
            bytes(6),
        ),
        # A type no engine reads.
        _raw(
            {"a": {"dtype": "Q9", "shape": [1], "data_offsets": [0, 1]}}, b"x"
        ),
        # Bytes after its last tensor.
        _raw(
            {"a": {"dtype": "U8", "shape": [1], "data_offsets": [0, 1]}},
            b"xx",
        ),
        _raw({"a": "not a tensor"}, b""),
        # Nested past what the parser's stack holds.
        _header(b'{"__metadata__":' + b"[" * 100_000 + b"]" * 100_000 + b"}"),
        # A number of more digits than Python reads.
        _header(b'{"__metadata__":{"a":' + b"9" * 5_000 + b"}}"),
        # A tensor named twice, which readers may resolve differently.
        _header(
            b'{"t":{"dtype":"U8","shape":[1],"data_offsets":[0,1]},'
            b'"t":{"dtype":"I8","shape":[1],"data_offsets":[0,1]}}',
            b"x",
        ),
        _raw({"__metadata__": {"a": {"b": "c"}}}, b""),
    ],
)
def test_refuses_a_malformed_safetensors_file(
    tmp_path: pathlib.Path, content: bytes
) -> None:
    with pytest.raises(tensors.InvalidFileError):
        tensors.read(_write(tmp_path, content))


def _gguf(tensor_bytes: int, declared: int) -> bytes:
    """A GGUF v3 file with one F16 tensor of `declared` elements."""
    name = b"blk.0.weight"
    head = b"GGUF" + struct.pack("<IQQ", 3, 1, 0)
    head += struct.pack("<Q", len(name)) + name
    head += struct.pack("<IQIQ", 1, declared, 1, 0)
    head += bytes(-len(head) % 32)
    return head + bytes(tensor_bytes)


def test_reads_a_gguf_table(tmp_path: pathlib.Path) -> None:
    header = tensors.read(_write(tmp_path, _gguf(8, 4)))

    assert header.format == "gguf"
    assert header.tensors["blk.0.weight"] == tensors.Tensor("1", (4,), 8)


def test_refuses_a_gguf_whose_tensors_run_past_its_end(
    tmp_path: pathlib.Path,
) -> None:
    with pytest.raises(tensors.InvalidFileError, match="past its end"):
        tensors.read(_write(tmp_path, _gguf(8, 64)))


@pytest.mark.parametrize(
    ("dtype", "quantized"),
    [
        ("2", True),  # GGUF Q4_0
        ("8", True),  # GGUF Q8_0
        ("F8_E5M2", True),
        ("0", False),  # GGUF F32
        ("1", False),  # GGUF F16
        ("30", False),  # GGUF BF16
        ("F16", False),
        ("F8_E4M3", False),
    ],
)
def test_quantized_says_what_sd_server_cannot_merge_into(
    dtype: str, quantized: bool
) -> None:
    assert tensors.quantized(tensors.Tensor(dtype, (32,), 18)) is quantized
