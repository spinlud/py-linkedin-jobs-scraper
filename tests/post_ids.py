"""Invented post ids, and the component key tokens LinkedIn would write them as."""

from __future__ import annotations

from base64 import urlsafe_b64encode
from datetime import datetime, timezone


def snowflake(created_at: str) -> int:
    """An id whose post was created at the time given, an ISO one in UTC"""
    moment = datetime.fromisoformat(created_at).replace(tzinfo=timezone.utc)
    return (int(moment.timestamp() * 1000) << 22) | 1234


def _varint(value: int) -> bytes:
    data = b''
    while value > 0x7F:
        data += bytes([value & 0x7F | 0x80])
        value >>= 7
    return data + bytes([value])


def token(field: int, *ids: int) -> str:
    """The token of a post: a message in the field given, of one zigzag varint per id"""
    message = b''.join(_varint(n << 3) + _varint(value << 1) for n, value in enumerate(ids, 1))
    data = bytes([field << 3 | 2]) + _varint(len(message)) + message
    return urlsafe_b64encode(data).decode().rstrip('=')
