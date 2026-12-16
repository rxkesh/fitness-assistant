from fitness.config import get_settings
from fitness.integrations.inference.openai_compatible import OpenAICompatibleProvider
from fitness.integrations.inference.provider import InferenceProvider


def get_inference_provider() -> InferenceProvider | None:
    """The configured provider, or None. FastAPI dependency; tests override it.

    For work a person asked for, so it may have a stopped model loaded when
    FITNESS_INFERENCE_LOAD_ON_DEMAND is set."""
    return _build(get_settings().inference_load_on_demand)


def get_background_inference_provider() -> InferenceProvider | None:
    """For work nobody is waiting on (the proactive checks). Never loads a model: a
    scheduled job should not take GPU memory on its own. It uses the model if it is
    already loaded, and otherwise goes without."""
    return _build(load_on_demand=False)


def _build(load_on_demand: bool) -> InferenceProvider | None:
    s = get_settings()
    if not (s.inference_base_url and s.inference_model):
        return None
    return OpenAICompatibleProvider(
        s.inference_base_url,
        s.inference_model,
        s.inference_api_key,
        ca_file=s.inference_ca_file,
        max_output_tokens=s.inference_max_output_tokens,
        load_on_demand=load_on_demand,
    )
