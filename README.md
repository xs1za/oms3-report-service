# OMS3 report service

`OMS3` - микросервис асинхронного построения отчетов. Сервис создает ресурс задачи формирования отчета (`ReportTask`), позволяет проверять ее состояние, отменять задачу и получать ссылку на результат после завершения.

## Функции

- Прием запроса на асинхронное построение отчета.
- Создание ресурса `ReportTask`.
- Возврат `202 Accepted`, `Location` и `Retry-After` при запуске операции.
- Получение состояния задачи отчета.
- Получение ссылки на скачивание результата.
- Формирование XLSX-отчета `shifts` по данным OMS5 за период `starts_at`.
- Отмена задачи отчета.
- Публикация события `report.requested` в Kafka.

## Текущая реализация

- OMS3 хранит ReportTask в PostgreSQL; повторный Idempotency-Key возвращает ту же задачу.
- Реальный XLSX строится только для reportType=shifts. Задача запускается в потоке приложения, файл хранится локально 30 дней.
- Для других reportType сервис имитирует статус и ссылку, но не создает файл. shifts с CSV/PDF отклоняется. Все report endpoints требуют Bearer token пользователя; подпись RS256 и claims проверяются локально по кэшированному JWKS OMS1, без вызова `/auth/verify` на каждом запросе.

## Ресурс задачи отчета

`ReportTask` - ресурс, представляющий одну задачу асинхронного формирования отчета и ее жизненный цикл.

Ресурс содержит:

- `taskId` - идентификатор задачи.
- `status` - текущее состояние.
- `progress` - прогресс выполнения.
- `parameters` - параметры запуска отчета.
- `result` - ссылка на результат после завершения.
- `error` - ошибка при неуспешном завершении.
- `createdAt`, `updatedAt`, `startedAt`, `completedAt`, `expiresAt` - временные метки.

Статусы:

| Статус | Значение |
| --- | --- |
| `queued` | Задача поставлена в очередь |
| `running` | Отчет формируется |
| `completed` | Отчет готов |
| `failed` | Формирование завершилось ошибкой |
| `cancelled` | Задача отменена |
| `expired` | Результат больше недоступен |

## Технологии

- Python 3.11
- FastAPI
- Uvicorn
- confluent-kafka

## API

Публичный контракт OMS3 находится в `api/openapi.yaml`. Gateway публикует report tasks как `/v1/report-tasks`, а problem events как `/v1/reports/problem-events`. Внутренние backend paths сервиса сохраняют prefix `/api/v1` и `/admin`; Gateway переписывает входящий request path.

### Health check

```http
GET /health
```

### Запустить формирование отчета

```http
POST /api/v1/report-tasks
Content-Type: application/json
Idempotency-Key: <uuid>
```

Реальный отчет сейчас поддерживает только shifts/XLSX. Для других reportType возвращается прототипный результат.

Тело запроса для reportType=shifts:

```json
{
  "reportType": "shifts",
  "filter": {
    "startsAtFrom": "2026-10-01T00:00:00Z",
    "startsAtTo": "2026-10-31T23:59:59Z"
  },
  "format": "xlsx"
}
```

Правила `shifts`:

- `startsAtFrom` и `startsAtTo` обязательны;
- границы периода включительные;
- период не должен превышать 366 календарных дней;
- формат строго `xlsx`;
- источник данных - `GET /internal/shifts` в OMS5;
- готовый XLSX хранится 30 дней;
- смены выгружаются без фильтрации по `failure_reason` и `payable_status`.

Колонки XLSX `shifts`:

| Колонка | Источник в `GET /internal/shifts` OMS5 |
| --- | --- |
| `shift_id` | `id` |
| `client_id` | `client_id` |
| `starts_at` | `starts_at` |
| `ends_at` | `ends_at` |
| `status` | `status` |
| `location` | `location` |
| `assigned_performer_id` | `assigned_performer_id` |
| `close_reason` | `close_reason` |
| `failure_reason` | `failure_reason` |
| `created_at` | `created_at` |
| `updated_at` | `updated_at` |
| `assigned_person_id` | `assigned_person_id` |
| `assigned_display_name` | `assigned_display_name` |
| `payable_id` | `payable_id` |
| `payable_amount` | `payable_amount` |
| `payable_currency` | `payable_currency` |
| `payable_status` | `payable_status` |
| `payable_reason` | `payable_reason` |

Первые 11 колонок и их порядок не меняются, колонки исполнителя и `performer_payables` добавляются после `updated_at`. OMS3 выводит значения из ответа OMS5 без пересчета суммы и без обращения к базе OMS5. Если OMS5 не вернул новые поля или payable отсутствует, смена остается в отчете, а новые ячейки пустые. Смены с `failure_reason=client_timesheet_missing` и `payable_status=owed` попадают в отчет с `assigned_person_id`, ФИО исполнителя, суммой, валютой и причиной выплаты.

Ответ `202 Accepted`:

```http
HTTP/1.1 202 Accepted
Location: /v1/report-tasks/tsk_123
Retry-After: 5
Content-Type: application/json
```

```json
{
  "taskId": "tsk_123",
  "status": "queued",
  "statusUrl": "/v1/report-tasks/tsk_123",
  "createdAt": "2026-09-12T03:50:00Z"
}
```

`statusUrl`, `downloadUrl` и `Location` всегда относительные и используют public prefix `/v1/report-tasks`. Внутренний backend prefix `/api/v1` и hostname OMS3 в ответы не попадают.

### Получить статус задачи

```http
GET /api/v1/report-tasks/{taskId}
```

Пример `running`:

```json
{
  "taskId": "tsk_123",
  "status": "running",
  "progress": 65,
  "createdAt": "2026-09-12T03:50:00Z",
  "updatedAt": "2026-09-12T03:53:12Z"
}
```

Пример `completed`:

Для reportType помимо shifts это симуляция; файл не создается.

```json
{
  "taskId": "tsk_123",
  "status": "completed",
  "progress": 100,
  "result": {
    "fileName": "orders-2026-09-12.xlsx",
    "downloadUrl": "/v1/report-tasks/tsk_123/download",
    "expiresAt": "2026-09-12T04:50:00Z"
  }
}
```

Для `reportType=shifts` результат содержит локальный download endpoint и срок хранения 30 дней:

```json
{
  "taskId": "tsk_123",
  "status": "completed",
  "progress": 100,
  "result": {
    "fileName": "shifts-tsk_123-20261001-20261031.xlsx",
    "downloadUrl": "/v1/report-tasks/tsk_123/download",
    "expiresAt": "2026-11-30T12:00:00Z",
    "sizeBytes": 4096
  }
}
```

### Скачать результат

```http
GET /api/v1/report-tasks/{taskId}/download
```

Ответ:

```json
{
  "downloadUrl": "https://storage.example.local/reports/orders-2026-09-12.xlsx",
  "expiresAt": "2026-09-12T04:50:00Z"
}
```

Для `reportType=shifts` endpoint возвращает XLSX-файл с MIME type:

```text
application/vnd.openxmlformats-officedocument.spreadsheetml.sheet
```

Если файл истек или был удален cleanup-логикой, endpoint возвращает `410 Gone`.

### Отменить задачу

```http
DELETE /api/v1/report-tasks/{taskId}
```

Успешный ответ:

```http
HTTP/1.1 204 No Content
```

## Kafka events

- `report.requested` - создан запрос на построение отчета.
- `report.cancelled` - задача отчета отменена.

Consumer-ов у `report.requested` и `report.cancelled` сейчас нет.

Consumer:

- `operations.shift.status_changed` - изменение статуса смены; `OMS3` помечает report cache по `shift_id` как stale и обеспечивает идемпотентность по `event_id`.

Ошибки обработки `operations.shift.status_changed` сохраняются в `problem_events`. Технические ошибки проходят RabbitMQ DLX/TTL retry: 5 минут, 15 минут, 1 час. После неуспешной попытки через 1 час событие переходит в `manual_review`. Бизнес-ошибки переходят в `pending`, ошибки контракта - в `dlq`.

Problem events OMS3 публикует audit-события в `oms.audit.v1` через `audit_outbox`; consumer `platform.oms-audit` индексирует их в OpenSearch, невалидные сообщения уходят в `oms.audit.v1.dlq`. Подробности: `platform/docs/AUDIT_PIPELINE.md`.

## Problem events API

Доступ к ops API зависит от `OPS_AUTH_MODE`:

- `local_header` разрешён только при `APP_ENV=local` и требует заголовок `X-Operational-Role: operations`. Actor записывается как `operations`.
- `oms1_jwt` требует Bearer JWT с ролью `manager`, `supervisor` или `administrator`. Actor берётся из claims: `actor_id=uid`, `actor_name=sub`.

При `APP_ENV`, отличном от `local`, запуск с `OPS_AUTH_MODE=local_header` завершается configuration error.

На dev- и production-стендах используется `OPS_AUTH_MODE=oms1_jwt`. `local_header` применяется только в локальных тестах.

Внутренние backend paths:

```http
GET /admin/problem-events
GET /admin/problem-events/{problemEventId}
POST /admin/problem-events/{problemEventId}/reprocess
POST /admin/problem-events/{problemEventId}/ignore
POST /admin/problem-events/{problemEventId}/manual-review
POST /admin/problem-events/{problemEventId}/dlq
```

Публичный ops contract использует `/v1/reports/problem-events`.

## Переменные окружения

| Переменная | Значение по умолчанию | Назначение |
| --- | --- | --- |
| `SERVICE_NAME` | `OMS3` | Имя сервиса |
| `APP_ENV` | `production` | Окружение; `local` разрешает `local_header` |
| `OPS_AUTH_MODE` | `oms1_jwt` | Режим авторизации ops API: `oms1_jwt` или `local_header` |
| `OMS1_AUTH_BASE_URL` | `http://oms1.oms.svc.cluster.local` | Base URL OMS1 для JWKS |
| `OMS1_JWKS_URL` | `<OMS1_AUTH_BASE_URL>/.well-known/jwks.json` | JWKS endpoint OMS1 |
| `JWKS_CACHE_TTL_SECONDS` | `300` | TTL кэша публичных ключей |
| `JWKS_FETCH_TIMEOUT_SECONDS` | `5` | Timeout загрузки JWKS |
| `JWT_ISSUER` | `urn:it-spectr:oms1` | Ожидаемый issuer user JWT |
| `JWT_AUDIENCE` | `oms-api` | Ожидаемая audience user JWT |
| `DATABASE_URL` | postgresql://oms3:oms3@oms3-postgres:5432/oms3 | PostgreSQL для задач отчетов |
| `KAFKA_BOOTSTRAP_SERVERS` | `kafka.oms.svc.cluster.local:9092` | Kafka bootstrap servers |
| `KAFKA_SHIFT_STATUS_GROUP_ID` | `oms3.shift-status-cache` | Consumer group для `operations.shift.status_changed` |
| `RABBITMQ_URL` | `amqp://oms:oms@rabbitmq.oms.svc.cluster.local:5672/%2F` | RabbitMQ connection URL |
| `PROBLEM_EVENTS_RETRY_EXCHANGE` | `problem-events.retry.exchange` | Exchange retry problem events |
| `PROBLEM_EVENTS_REPROCESS_EXCHANGE` | `problem-events.reprocess.exchange` | Exchange reprocess problem events |
| `PROBLEM_EVENTS_RETRY_5M_QUEUE` | `problem-events.retry.5m` | Retry queue 5 минут |
| `PROBLEM_EVENTS_RETRY_15M_QUEUE` | `problem-events.retry.15m` | Retry queue 15 минут |
| `PROBLEM_EVENTS_RETRY_1H_QUEUE` | `problem-events.retry.1h` | Retry queue 1 час |
| `PROBLEM_EVENTS_REPROCESS_QUEUE` | `problem-events.reprocess` | Очередь автоматической повторной обработки |
| `PROBLEM_EVENTS_MANUAL_REPROCESS_QUEUE` | `problem-events.reprocess.manual` | Очередь ручной повторной обработки |
| `OMS5_INTERNAL_BASE_URL` | `http://oms5.oms.svc.cluster.local` | Base URL OMS5 для internal API смен |
| `OMS5_INTERNAL_SERVICE_SECRET` | _нет_ | Общий секрет для `X-Service-Token` при вызове OMS5 `/internal/shifts` |
| `REPORT_STORAGE_DIR` | `/tmp/oms3-reports` | Локальная директория хранения сформированных report-файлов |

## Локальный запуск

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
set APP_ENV=local
set OPS_AUTH_MODE=local_header
set OMS1_AUTH_BASE_URL=http://localhost:8001
uvicorn app.main:app --reload --host 0.0.0.0 --port 8003
```

Для локальной проверки ops API без JWT используйте `APP_ENV=local` и `OPS_AUTH_MODE=local_header`. Report API всё равно проверяет user JWT по JWKS OMS1.

Встроенный Swagger UI FastAPI для OMS3:

```text
http://localhost:8003/docs
```

Это Swagger только текущего сервиса OMS3. Общая Swagger UI страница для единой спецификации `platform/contracts/openapi_oms_microservices.json` запускается отдельно из корня проекта и открывается без `/docs`:

```powershell
docker rm -f oms-swagger-ui 2>$null
docker run -d --rm `
  --name oms-swagger-ui `
  -p 8088:8080 `
  -e SWAGGER_JSON=/spec/platform/contracts/openapi_oms_microservices.json `
  -v "D:/ProjectsDocker/extrawork:/spec" `
  swaggerapi/swagger-ui:v5.17.14
```

```text
http://localhost:8088
```

Через Gateway доступны API и операционный health endpoint `http://ops.oms.test/oms3/health`. Встроенный Swagger UI через Gateway не публикуется; для него используйте port-forward из раздела Kubernetes.

## Docker

```bash
docker build -t oms3:latest .
docker run --rm -p 8003:8000 oms3:latest
```

## Kubernetes

```bash
kubectl apply -f ../platform/k8s/namespace.yaml
kubectl apply -f k8s/
kubectl -n oms port-forward svc/oms3 8003:80
```

После port-forward встроенный Swagger UI OMS3 доступен по адресу:

```text
http://localhost:8003/docs
```
