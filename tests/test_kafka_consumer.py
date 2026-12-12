import threading
import unittest
from unittest.mock import patch

from app.kafka import consume_events, consumer_ready


class FakeConsumer:
    instances: list["FakeConsumer"] = []
    fail_subscribe = 0
    fail_poll = 0
    stop_event: threading.Event | None = None
    successful_polls = 0

    def __init__(self, config):
        self.config = config
        self.subscribed = False
        self.closed = False
        self.poll_calls = 0
        FakeConsumer.instances.append(self)

    def subscribe(self, topics):
        if FakeConsumer.fail_subscribe > 0:
            FakeConsumer.fail_subscribe -= 1
            raise RuntimeError("subscribe failed")
        self.subscribed = True

    def poll(self, timeout):
        self.poll_calls += 1
        if FakeConsumer.fail_poll > 0:
            FakeConsumer.fail_poll -= 1
            raise RuntimeError("poll failed")
        FakeConsumer.successful_polls += 1
        if FakeConsumer.successful_polls >= 2 and FakeConsumer.stop_event is not None:
            FakeConsumer.stop_event.set()
        return None

    def close(self):
        self.closed = True


class KafkaConsumerRecoveryTest(unittest.TestCase):
    def setUp(self):
        FakeConsumer.instances = []
        FakeConsumer.fail_subscribe = 0
        FakeConsumer.fail_poll = 0
        FakeConsumer.successful_polls = 0

    def run_consumer(self):
        stop_event = threading.Event()
        FakeConsumer.stop_event = stop_event
        with patch("app.kafka.Consumer", FakeConsumer):
            consume_events("operations.shift.status_changed", "oms3.test", lambda payload, metadata: None, stop_event)
        return stop_event

    def test_recreates_consumer_when_subscribe_fails(self):
        FakeConsumer.fail_subscribe = 1
        self.run_consumer()
        self.assertEqual(len(FakeConsumer.instances), 2)
        self.assertTrue(FakeConsumer.instances[0].closed)
        self.assertTrue(FakeConsumer.instances[1].subscribed)
        self.assertFalse(consumer_ready())

    def test_recreates_consumer_when_poll_fails(self):
        FakeConsumer.fail_poll = 1
        self.run_consumer()
        self.assertEqual(len(FakeConsumer.instances), 2)
        self.assertTrue(FakeConsumer.instances[0].closed)
        self.assertTrue(FakeConsumer.instances[1].subscribed)
        self.assertFalse(consumer_ready())


if __name__ == "__main__":
    unittest.main()
