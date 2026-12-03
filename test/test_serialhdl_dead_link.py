import pytest

from klippy import serialhdl


class _Response:
    len = 0
    notify_id = 0


class _FfiMain:
    def new(self, ctype):
        return _Response()


class _FfiLib:
    # serialqueue_pull reports len < 0 once the C side saw EOF or an exit
    def serialqueue_pull(self, serialqueue, response):
        response.len = -1


class _Reactor:
    def __init__(self):
        self.completed = []

    def async_complete(self, completion, result):
        self.completed.append((completion, result))

    def completion(self):
        raise AssertionError("must not wait on a dead link")


def _reader():
    sr = serialhdl.SerialReader.__new__(serialhdl.SerialReader)
    sr.ffi_main = _FfiMain()
    sr.ffi_lib = _FfiLib()
    sr.serialqueue = object()
    sr.reactor = _Reactor()
    sr.mcu = None
    sr.warn_prefix = ""
    sr.last_notify_id = 0
    sr.pending_notifications = {}
    sr.can_wait_acks = True
    return sr


def test_dead_link_fails_pending_waits():
    sr = _reader()
    waiter = object()
    sr.pending_notifications[1] = waiter
    sr._bg_thread()
    assert sr.reactor.completed == [(waiter, None)]
    assert not sr.can_wait_acks


def test_wait_after_dead_link_raises_instead_of_hanging():
    sr = _reader()
    sr._bg_thread()
    sr.reactor.completion = lambda: object()
    with pytest.raises(serialhdl.error):
        sr.raw_send_wait_ack(b"", 0, 0, None)
    assert sr.pending_notifications == {}
