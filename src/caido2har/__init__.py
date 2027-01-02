"""caido2har — convert Caido proxy JSON or CSV exports into a HAR 1.2 file."""

from __future__ import annotations

from .cli import cli
from .core import (
    __version__,
    _split_head_body,
    caido_to_har,
    decode_caido_raw,
    expand_inputs,
    parse_raw_request,
    parse_raw_response,
)

__all__ = [
    "__version__",
    "_split_head_body",
    "caido_to_har",
    "cli",
    "decode_caido_raw",
    "expand_inputs",
    "parse_raw_request",
    "parse_raw_response",
]
