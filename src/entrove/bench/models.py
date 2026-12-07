"""Building a toolset's models (OpenRouter), and counting which upstream OpenRouter routed each response to."""

from __future__ import annotations

import asyncio
import os
from collections import Counter
from typing import Any

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.settings import ModelSettings

from .env import Unsupported
from .toolset import Models, Toolset

# The providers the bench can build, and the regions each guarantees (none: OpenRouter routes anywhere).
PROVIDERS: dict[str, set[str]] = {"openrouter": set()}

# (model, upstream provider, "byok" or "own credit") -> responses, for every model call of the process.
RETRIES = 2
ROUTES: Counter[tuple[str, str, str]] = Counter()


class Routed(WrapperModel):
    """Counts which upstream OpenRouter used for each response, and whether it was BYOK or its own credit."""

    async def request(self, *args: Any, **kwargs: Any) -> Any:
        attempt = 0
        while True:
            try:
                response = await super().request(*args, **kwargs)
                break
            except ModelHTTPError as e:
                # OpenRouter falls through its upstreams; a rate-limited or unavailable one often answers on a retry.
                if attempt == RETRIES or e.status_code not in (404, 408, 429, 500, 502, 503):
                    raise
                ROUTES[(self.model_name, f"error {e.status_code}", "retried")] += 1
                await asyncio.sleep(2 * 2**attempt)
                attempt += 1
        d = response.provider_details or {}
        ROUTES[(self.model_name, str(d.get("downstream_provider")), "byok" if d.get("is_byok") else "own credit")] += 1
        return response


def routes() -> list[dict[str, Any]]:
    return [{"model": m, "upstream": u, "billing": b, "responses": n} for (m, u, b), n in sorted(ROUTES.items())]


def model_ids(toolset: Toolset) -> tuple[str, str]:
    """The loop and intake model ids: the toolset's, unless <NAME>_LOOP_MODEL / <NAME>_INTAKE_MODEL say otherwise."""
    p, spec = toolset.env_prefix(), toolset.models
    return os.environ.get(f"{p}_LOOP_MODEL", spec.loop), os.environ.get(f"{p}_INTAKE_MODEL", spec.intake)


def build_models(toolset: Toolset) -> Models:
    """The toolset's own models if it builds them; else the bench's, refusing a spec it can't satisfy."""
    spec = toolset.models
    if (own := toolset.build_models(spec)) is not None:
        return own
    regions = PROVIDERS.get(spec.provider)
    if regions is None or (spec.region and spec.region not in regions):
        where = f" in {spec.region}" if spec.region else ""
        can = ", ".join(f"{p} ({', '.join(sorted(r)) or 'any region'})" for p, r in PROVIDERS.items())
        raise Unsupported(f"toolset {toolset.name} needs {spec.provider}{where}; the bench builds: {can}")
    provider = OpenRouterProvider(api_key=os.environ["OPENROUTER_API_KEY"])
    settings = ModelSettings(temperature=0)
    loop_id, intake_id = model_ids(toolset)
    loop = Routed(OpenRouterModel(loop_id, provider=provider, settings=settings))
    # Intake falls back to the loop model when the intake model stays unavailable after retries.
    intake = FallbackModel(Routed(OpenRouterModel(intake_id, provider=provider, settings=settings)), loop)
    return Models(loop=loop, intake=intake)
