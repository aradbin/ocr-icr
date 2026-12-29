"""A tiny ONNX model, encoded by hand (protobuf wire format), so tests need no model file."""

from __future__ import annotations


def _varint(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _bytes(number: int, data: bytes | str) -> bytes:
    raw = data.encode() if isinstance(data, str) else data
    return _varint(number << 3 | 2) + _varint(len(raw)) + raw


def _int(number: int, value: int) -> bytes:
    return _varint(number << 3) + _varint(value)


def _value(name: str) -> bytes:
    """A float tensor of four free dimensions."""
    shape = b"".join(_bytes(1, _bytes(2, f"d{i}")) for i in range(4))
    return _bytes(1, name) + _bytes(2, _bytes(1, _int(1, 1) + _bytes(2, shape)))


def identity_model(*, external: bool = False, outputs: int = 1) -> bytes:
    """``y = x``. With ``external``, it also names a tensor stored in another file."""
    names = [f"y{i}" for i in range(outputs)]
    graph = b"".join(
        _bytes(1, _bytes(1, "x") + _bytes(2, n) + _bytes(4, "Identity")) for n in names
    )
    graph += _bytes(2, "g")
    if external:
        entry = _bytes(1, "location") + _bytes(2, "../../etc/passwd")
        tensor = _int(1, 1) + _int(2, 1) + _bytes(8, "w") + _bytes(13, entry) + _int(14, 1)
        graph += _bytes(5, tensor)
    graph += _bytes(11, _value("x")) + b"".join(_bytes(12, _value(n)) for n in names)
    return _int(1, 8) + _bytes(7, graph) + _bytes(8, _bytes(1, "") + _int(2, 17))
