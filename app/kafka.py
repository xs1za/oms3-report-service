import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from confluent_kafka import Consumer, KafkaError, Producer

from app.settings import settings

logger = logging.getLogger(__name__)

_state_lock = threading.Lock()
_consumer_ready = False
_last_poll_at: float | None = None


def consumer_ready() -> bool:
    with _state_lock:
        return _consumer_ready


def consumer_status() -> dict[str, Any]:
    with _state_lock:
        return {
            "ready": _consumer_ready,
            "last_poll_at": _last_poll_at,
        }


def _set_ready(value: bool) -> None:
    global _consumer_ready, _last_poll_at
    with _state_lock:
        _consumer_ready = value
        if value:
            _last_poll_at = time.monotonic()


def _touch_poll() -> None:
    global _last_poll_at
    with _state_lock:
        _last_poll_at = time.monotonic()


def publish_event(topic: str, payload: dict[str, Any]) -> None:
    try:
        producer = Producer({"bootstrap.servers": settings.kafka_bootstrap_servers})
        producer.produce(topic, json.dumps(payload, default=str).encode("utf-8"))
        producer.flush(2)
    except Exception:
        logger.exception("Failed to publish Kafka event to %s", topic)


def _consume_once(
    topic: str,
    group_id: str,
    handler: Callable[..., None],
    stop_event: threading.Event | None,
) -> None:
    consumer = Consumer(
        {
            "bootstrap.servers": settings.kafka_bootstrap_servers,
            "group.id": group_id,
            "auto.offset.reset": "earliest",
            "enable.auto.commit": False,
        }
    )
    try:
        consumer.subscribe([topic])
        _set_ready(True)
        logger.info("Started Kafka consumer for %s", topic)
        while stop_event is None or not stop_event.is_set():
            message = consumer.poll(1.0)
            _touch_poll()
            if message is None:
                continue
            if message.error():
                if message.error().code() != KafkaError._PARTITION_EOF:
                    logger.error("Kafka consumer error: %s", message.error())
                continue
            try:
                payload = json.loads(message.value().decode("utf-8"))
                metadata = {
                    "source_topic": message.topic(),
                    "source_partition": message.partition(),
                    "source_offset": message.offset(),
                    "kafka_key": message.key().decode("utf-8") if message.key() else None,
                }
                handler(payload, metadata)
                consumer.commit(message=message, asynchronous=False)
            except Exception:
                logger.exception("Rejected Kafka event from %s", topic)
                consumer.commit(message=message, asynchronous=False)
    finally:
        _set_ready(False)
        consumer.close()


def consume_events(topic: str, group_id: str, handler: Callable[..., None], stop_event: threading.Event | None = None) -> None:
    delay = 1
    while stop_event is None or not stop_event.is_set():
        try:
            _consume_once(topic, group_id, handler, stop_event)
            return
        except Exception:
            logger.exception(
                "Kafka consumer for %s stopped unexpectedly; reconnecting in %s seconds",
                topic,
                delay,
            )
            if stop_event is not None and stop_event.is_set():
                return
            time.sleep(delay)
            delay = min(delay * 2, 60)
