from functools import lru_cache

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel


from traceguard_oncall_agent.core.config import get_settings


@lru_cache
def get_llm(temperature: float = 0.0) -> BaseChatModel:
	"""获取langchain聊天统一模型  temperature = 0 降低幻觉"""
	settings = get_settings()
	return init_chat_model(
		model=settings.openai_model,
		model_provider='openai',
		temperature=temperature,
		api_key=settings.openai_api_key,
		base_url=settings.openai_base_url,
		timeout=60.0,

	)
