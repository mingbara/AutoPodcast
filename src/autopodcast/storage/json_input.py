"""Bounded reads and strict UTF-8 JSON decoding at local file boundaries."""

import json
import os
import stat
from pathlib import Path
from typing import NoReturn

from pydantic import BaseModel

TRANSCRIPT_JSON_LIMIT = 8 * 1024 * 1024


class JSONInputError(ValueError):
    """Input error without file contents or paths in its diagnostic."""


def read_bounded(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise JSONInputError("Input is not a regular file within the size limit")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise JSONInputError("Input exceeds the size limit")
        return data


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate JSON key")
    return result


def _invalid_constant(_: str) -> NoReturn:
    raise ValueError("Invalid JSON constant")


def _check_unicode(value: object) -> None:
    """json.loads accepts escaped lone surrogates, even in object keys."""
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            _check_unicode(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _check_unicode(item)


def parse_json[T: BaseModel](
    model: type[T], data: bytes, *, max_nodes: int | None = None, max_list: int | None = None
) -> T:
    try:
        obj = json.loads(
            data.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_invalid_constant
        )
        _check_unicode(obj)
        if max_nodes is not None or max_list is not None:
            stack = [obj]
            nodes = 0
            while stack:
                item = stack.pop()
                nodes += 1
                if max_nodes is not None and nodes > max_nodes:
                    raise ValueError("JSON structure exceeds node limit")
                if isinstance(item, list):
                    if max_list is not None and len(item) > max_list:
                        raise ValueError("JSON list exceeds item limit")
                    stack.extend(item)
                elif isinstance(item, dict):
                    stack.extend(item.values())
        return model.model_validate(obj, strict=True)
    except UnicodeError:
        raise JSONInputError(f"Invalid Unicode in {model.__name__} JSON") from None
    except (ValueError, RecursionError):
        raise JSONInputError(f"Invalid {model.__name__} JSON or unsupported schema") from None
