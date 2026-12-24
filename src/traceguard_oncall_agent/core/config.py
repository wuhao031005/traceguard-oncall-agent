from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

#指向根目录 向上取四层
ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
	"""全局配置类：从.env文件读取并校验"""

	model_config = SettingsConfigDict(
		env_file=ROOT_DIR / ".env",
		env_file_encoding="utf-8",
		extra="ignore",
	)

	# 本地模型路径
	EMBEDDING_MODEL_PATH: str
	RERANKER_MODEL_PATH: str

	# API
	openai_model: str = "qwen-plus"
	openai_api_key: str
	openai_base_url: str

	# Redis 和 Milvus
	milvus_uri: str = "http://localhost:19530"
	milvus_collection: str = "traceguard_runbooks"
	redis_url: str = "redis://localhost:6379/0"

	#mineru
	mineru_api_key: str


@lru_cache
def get_settings() -> Settings:
	"""单例缓存：整个程序运行期间只读取一次 .env 文件。"""
	return Settings()
