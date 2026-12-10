"""Record and replay provider-neutral completions keyed by request hash."""

import hashlib
import json
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from datapulse_core.errors import ConfigurationError, InvalidInputError, NotFoundError
from datapulse_core.interfaces import LLMProvider, LLMRequest, LLMResponse


def prompt_hash(request: LLMRequest) -> str:
    """Hash all settings and content that make up a completion request."""
    try:
        canonical = json.dumps(
            request.model_dump(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        raise InvalidInputError("the LLM request must contain valid JSON") from None
    return hashlib.sha256(canonical).hexdigest()


class _Cassette(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    request: LLMRequest
    response: LLMResponse


class CassetteProvider:
    """Replay a recorded request or record a fresh response from a live provider."""

    def __init__(self, directory: Path, *, recorder: LLMProvider | None = None) -> None:
        self._directory = directory
        self._recorder = recorder

    def complete(self, request: LLMRequest) -> LLMResponse:
        key = prompt_hash(request)
        path = self._directory / f"{key}.json"
        if self._recorder is None:
            return self._read(path, key)
        response = self._recorder.complete(request)
        self._write(path, _Cassette(version=1, request=request, response=response))
        return response

    @staticmethod
    def _read(path: Path, key: str) -> LLMResponse:
        try:
            cassette = _Cassette.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            raise NotFoundError(
                "no LLM cassette for request", context={"prompt_hash": key}
            ) from None
        except (OSError, ValidationError):
            raise ConfigurationError(
                "cannot read LLM cassette", context={"prompt_hash": key}
            ) from None
        if prompt_hash(cassette.request) != key:
            raise ConfigurationError(
                "LLM cassette request does not match its filename", context={"prompt_hash": key}
            )
        return cassette.response

    @staticmethod
    def _write(path: Path, cassette: _Cassette) -> None:
        temporary: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write((cassette.model_dump_json(indent=2) + "\n").encode("utf-8"))
            temporary.replace(path)
        except (OSError, ValueError):
            raise ConfigurationError(
                "cannot save LLM cassette", context={"prompt_hash": path.stem}
            ) from None
        finally:
            if temporary is not None:
                with suppress(OSError):
                    temporary.unlink(missing_ok=True)
