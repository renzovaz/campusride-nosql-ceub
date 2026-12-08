"""Configuração via variáveis de ambiente (12-factor). Nenhuma senha fica no código."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_DIR / ".env", extra="ignore")

    # Redis
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_password: str | None = None
    redis_db: int = 0

    # Cassandra
    cassandra_hosts: str = "localhost"
    cassandra_port: int = 9042
    cassandra_keyspace: str = "campusride"

    # MongoDB — fora do Docker monta a URI a partir das credenciais do .env
    mongo_uri: str | None = None
    mongo_app_user: str = "campusride"
    mongo_app_password: str = ""
    mongo_port: int = 27017
    mongo_db: str = "campusride"

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""

    timezone: str = "America/Sao_Paulo"

    # TTLs do estado volátil (Redis)
    ttl_corrida_aguardando: int = 7200      # solicitação órfã expira em 2h (Marco 1)
    ttl_corrida_em_andamento: int = 14400   # corrida "esquecida" em andamento expira em 4h
    ttl_corrida_finalizada: int = 3600      # após concluir/cancelar, fica 1h no Redis e some
    ttl_motorista_online: int = 300         # heartbeat de localização do motorista

    # Projetor de eventos (Redis Stream -> Cassandra/Neo4j)
    projector_enabled: bool = True
    projector_max_tentativas: int = 5
    projector_idle_retry_ms: int = 5000
    expiry_listener_enabled: bool = True

    # Demonstração pública (tudo desligado por padrão; ligado em deploy/compose.prod.yml)
    rate_limit_por_minuto: int = 0          # requisições HTTP por IP por minuto (0 = sem limite)
    admin_token: str = ""                   # se definido, exige X-Admin-Token nas rotas administrativas
    perfis_protegidos_prefixo: str = ""     # RAs com este prefixo (dados do seed) não podem ser editados/excluídos

    @property
    def mongo_connection_uri(self) -> str:
        if self.mongo_uri:
            return self.mongo_uri
        return (
            f"mongodb://{self.mongo_app_user}:{self.mongo_app_password}"
            f"@localhost:{self.mongo_port}/?authSource=admin"
        )

    @property
    def cassandra_host_list(self) -> list[str]:
        return [h.strip() for h in self.cassandra_hosts.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
