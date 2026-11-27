# OMS3 backlog

- Перенести выполнение report.build в RabbitMQ worker с retry и DLQ.
- Перенести файлы отчетов во внешнее файловое/object storage с TTL и контролем доступа.
- Добавить проверку пользовательских Bearer tokens через OMS1.
- Публиковать report.completed и report.failed после выполнения worker job.
- Заменить in-memory dedup `operations.shift.status_changed` (`processed_shift_status_events` в `app/main.py`) на persistent inbox по `event_id`; после рестарта повторная доставка сейчас обрабатывается снова. Закрывается задачей `OMS-ADMIN-0001`.
- Расширить построение отчетов за пределы shifts/XLSX; другие reportType пока используют прототипный результат, а shifts отклоняет CSV/PDF.
- Расширить `GET /metrics` после `OMS-ADMIN-0001` и `OMS-ADMIN-0002`: метрики report worker, RabbitMQ consumer и HTTP latency. Endpoint и scrape-аннотации Prometheus появляются в задаче `OMS-ADMIN-0001`, метрики problem event worker, relay и reaper входят в `OMS-ADMIN-0002`.
- Развивать audit-события problem events после `INFRA-OPS-0005`: дополнительные поля и долгосрочный архив больше 30 дней. `correlation_id` и `trace_id` входят в схему версии 1 и producer `audit_outbox` задачи `OMS-ADMIN-0001`; audit-релей входит в `OMS-ADMIN-0002`, topic `oms.audit.v1` и consumer входят в `INFRA-OPS-0005`.
