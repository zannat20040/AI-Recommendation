"""Provider-agnostic structured-output LLM interface.

Temporary abstraction while the delta check runs on a free Gemini key: the
pipeline depends only on StructuredLLM, so switching to the production model
later is a config change (LLM_PROVIDER) plus at most a new adapter here.

Every adapter must return output validated against the caller's Pydantic
schema via the provider's native structured-output feature — never raw text
parsing.
"""

from typing import Protocol, TypeVar

from anthropic import AsyncAnthropic
from google import genai
from google.genai import types as genai_types
from pydantic import BaseModel

from app.core.config import Settings

T = TypeVar("T", bound=BaseModel)


class LLMNotConfiguredError(Exception):
    def __init__(self, env_var: str) -> None:
        super().__init__(f"{env_var} is not configured")


class LLMOutputError(Exception):
    """The provider returned no output conforming to the requested schema."""


class StructuredLLM(Protocol):
    model: str

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T: ...


class GeminiStructuredLLM:
    def __init__(self, api_key: str, model: str) -> None:
        self.model = model
        self._client = genai.Client(api_key=api_key)

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        response = await self._client.aio.models.generate_content(
            model=self.model,
            contents=user,
            config=genai_types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_schema=schema,
            ),
        )
        parsed = response.parsed
        if not isinstance(parsed, schema):
            raise LLMOutputError(f"gemini returned no parsed {schema.__name__} output")
        return parsed


class AnthropicStructuredLLM:
    def __init__(self, api_key: str, model: str) -> None:
        self.model = model
        self._client = AsyncAnthropic(api_key=api_key)

    async def generate_structured(self, *, system: str, user: str, schema: type[T]) -> T:
        response = await self._client.messages.parse(
            model=self.model,
            max_tokens=16000,
            thinking={"type": "adaptive"},
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
        )
        if response.stop_reason == "refusal" or response.parsed_output is None:
            raise LLMOutputError(f"anthropic produced no parsed output ({response.stop_reason})")
        return response.parsed_output


def get_structured_llm(settings: Settings) -> StructuredLLM:
    if settings.llm_provider == "gemini":
        if not settings.gemini_api_key:
            raise LLMNotConfiguredError("GEMINI_API_KEY")
        return GeminiStructuredLLM(settings.gemini_api_key, settings.gemini_model)
    if settings.llm_provider == "anthropic":
        if not settings.anthropic_api_key:
            raise LLMNotConfiguredError("ANTHROPIC_API_KEY")
        return AnthropicStructuredLLM(settings.anthropic_api_key, settings.anthropic_model)
    raise ValueError(f"unknown llm_provider: {settings.llm_provider!r}")
