from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    service_name: str = "OMS3"
    root_path: str = ""
    app_env: str = "production"
    ops_auth_mode: str = "oms1_jwt"
    kafka_bootstrap_servers: str = "kafka.oms.svc.cluster.local:9092"
    kafka_shift_status_group_id: str = "oms3.shift-status-cache"
    rabbitmq_url: str = "amqp://oms:oms@rabbitmq.oms.svc.cluster.local:5672/%2F"
    oms1_auth_base_url: str = "http://oms1.oms.svc.cluster.local"
    oms1_jwks_url: str = ""
    jwt_issuer: str = "urn:it-spectr:oms1"
    jwt_audience: str = "oms-api"
    jwks_cache_ttl_seconds: int = 300
    jwks_fetch_timeout_seconds: float = 5.0
    jwt_leeway_seconds: int = 30
    service_client_id: str = "OMS3"
    service_client_secret: str = ""
    problem_events_retry_exchange: str = "problem-events.retry.exchange"
    problem_events_reprocess_exchange: str = "problem-events.reprocess.exchange"
    problem_events_retry_5m_queue: str = "problem-events.retry.5m"
    problem_events_retry_15m_queue: str = "problem-events.retry.15m"
    problem_events_retry_1h_queue: str = "problem-events.retry.1h"
    problem_events_reprocess_queue: str = "problem-events.reprocess"
    problem_events_manual_reprocess_queue: str = "problem-events.reprocess.manual"
    problem_events_manual_action_stale_seconds: int = 600
    problem_events_lease_seconds: int = 300
    problem_events_lease_heartbeat_seconds: int = 60
    problem_events_reaper_interval_seconds: int = 60
    problem_events_outbox_batch_size: int = 100
    problem_events_outbox_max_attempts: int = 10
    problem_events_outbox_backoff_max_seconds: int = 300
    audit_outbox_batch_size: int = 200
    audit_outbox_max_attempts: int = 10
    audit_outbox_backoff_max_seconds: int = 300
    problem_event_actions_retention_days: int = 30
    problem_events_retention_days: int = 30
    problem_event_outbox_retention_days: int = 30
    problem_event_outbox_dead_retention_days: int = 90
    audit_outbox_retention_days: int = 30
    audit_outbox_dead_retention_days: int = 90
    problem_event_cleanup_batch_size: int = 1000
    problem_event_import_batch_size: int = 500
    problem_event_metrics_port: int = 9101
    oms_audit_topic: str = "oms.audit.v1"
    oms5_internal_base_url: str = "http://oms5.oms.svc.cluster.local"
    oms5_internal_service_secret: str = ""
    database_url: str = "postgresql://oms3:oms3@oms3-postgres:5432/oms3"
    report_storage_dir: str = "/data/reports"
    report_worker_lease_seconds: int = 300


settings = Settings()
