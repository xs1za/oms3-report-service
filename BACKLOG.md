# OMS3 Backlog

- Перенести выполнение report.build в RabbitMQ worker с retry и DLQ.
- Перенести файлы отчетов во внешнее файловое/object storage с TTL и контролем доступа.
- Добавить проверку пользовательских Bearer tokens через OMS1.
- Публиковать report.completed и report.failed после выполнения worker job.
- Расширить построение отчетов за пределы shifts/XLSX; другие reportType пока используют прототипный результат, а shifts отклоняет CSV/PDF.
