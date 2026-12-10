"""Saber Swarm engine "SSF1" storage files (Space Marine 2 config/*.cfg).

Layout (little-endian), reverse-engineered from SM2 Retail.exe (2026-12):
  0   b"SSF1"
  4   u64  len(payload)            payload = bytes [53:]
  12  u64  len(plain text)
  20  32 lowercase hex chars = md5(payload)
  52  u8   encoding type (2 = "deflateXorSkip")
  53  payload = XorSkip(zlib.compress(text, 6))

XorSkip (GameStorage.XorSkipEncodingKey, default 0xECAA649D, LE bytes 9d 64 aa ec):
  a byte N is copied as-is, the next N bytes are XORed with the rolling 4-byte key,
  then the next byte is again a plain run-length byte, and so on. The marker bytes
  are never XORed, so the transform is its own inverse.
"""
import hashlib
import struct
import zlib

MAGIC = b"SSF1"
HEADER_LEN = 53
ENC_DEFLATE_XOR_SKIP = 2
XOR_KEY = (0xECAA649D).to_bytes(4, "little")


class SSFError(ValueError):
    pass


def xor_skip(data: bytes, key: bytes = XOR_KEY) -> bytes:
    out = bytearray(data)
    run = 0
    done = 0
    ki = 0
    for i, b in enumerate(data):
        if done == run:
            run = b
            done = 0
        else:
            out[i] = b ^ key[ki]
            ki = (ki + 1) & 3
            done += 1
    return bytes(out)


def is_ssf(blob: bytes) -> bool:
    return blob[:4] == MAGIC


def decode_bytes(blob: bytes, verify: bool = True) -> bytes:
    if len(blob) < HEADER_LEN or blob[:4] != MAGIC:
        raise SSFError("not an SSF1 file")
    plen, tlen = struct.unpack_from("<QQ", blob, 4)
    md5 = blob[20:52].decode("ascii")
    enc = blob[52]
    payload = blob[HEADER_LEN:]
    if enc != ENC_DEFLATE_XOR_SKIP:
        raise SSFError(f"unsupported encoding type {enc}")
    if verify:
        if plen != len(payload):
            raise SSFError(f"payload length {len(payload)} != header {plen}")
        if hashlib.md5(payload).hexdigest() != md5.lower():
            raise SSFError("md5 mismatch")
    text = zlib.decompress(xor_skip(payload))
    if verify and len(text) != tlen:
        raise SSFError(f"text length {len(text)} != header {tlen}")
    return text


def encode_bytes(text: bytes, level: int = 6) -> bytes:
    payload = xor_skip(zlib.compress(text, level))
    return (MAGIC + struct.pack("<QQ", len(payload), len(text))
            + hashlib.md5(payload).hexdigest().encode("ascii")
            + bytes([ENC_DEFLATE_XOR_SKIP]) + payload)


def decode(blob: bytes) -> str:
    return decode_bytes(blob).decode("utf-8")


def encode(text: str) -> bytes:
    return encode_bytes(text.encode("utf-8"))
