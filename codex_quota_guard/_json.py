"""Strict JSON decoding for callers that enforce their own size limit."""

import json
import math


def _unique_object(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _finite_number(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Non-finite JSON value")
    return value


def _wire_integer(text: str) -> int:
    if len(text.removeprefix("-")) > 19:
        raise ValueError("JSON integer exceeds the wire limit")
    value = int(text)
    if not -(2**63) <= value < 2**63:
        raise ValueError("JSON integer exceeds the wire limit")
    return value


def strict_loads(data: bytes):
    return json.loads(
        data.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_finite_number,
        parse_float=_finite_number,
        parse_int=_wire_integer,
    )
