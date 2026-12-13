from fitness.config import get_settings
from fitness.integrations.inference.openai_compatible import OpenAICompatibleProvider
from fitness.integrations.inference.provider import InferenceProvider


def get_inference_provider() -> InferenceProvider | None:
    """The configured provider, or None. FastAPI dependency; tests override it."""
    s = get_settings()
    if not (s.inference_base_url and s.inference_model):
        return None
    return OpenAICompatibleProvider(
        s.inference_base_url,
        s.inference_model,
        s.inference_api_key,
        ca_file=s.inference_ca_file,
        max_output_tokens=s.inference_max_output_tokens,
    )
