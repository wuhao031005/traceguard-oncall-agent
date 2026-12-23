from functools import lru_cache

from openai import OpenAI

from traceguard_oncall_agent.core.config import get_settings


@lru_cache
def get_openai_client() -> OpenAI:
	settings = get_settings()
	return OpenAI(
		api_key=settings.openai_api_key,
		base_url=settings.openai_base_url,
		timeout=60.0,
	)






























