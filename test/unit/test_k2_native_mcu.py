"""Host side of Kalico's own K2 main and nozzle MCU firmware.

z_align, the nozzle motor tunnel and the motor address pins pick the stock
Creality protocol or Kalico's from the MCU's constants. The MCUs, serial
link and reactor are fakes.
"""

import importlib
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "klippy"))

from extras import k2_native  # noqa: E402
from extras import motor_control as mc  # noqa: E402

NATIVE = {k2_native.NATIVE_CONSTANT: 1}


class Mcu:
    def __init__(self, constants):
        self.constants = constants

    def get_constants(self):
        return dict(self.constants)


def test_is_native():
    assert k2_native.is_native(Mcu(NATIVE))
    assert not k2_native.is_native(Mcu({"MCU": "gd32f303xb"}))


# -- nozzle motor tunnel ------------------------------------------------------


class Completion:
    def __init__(self, reactor):
        self.reactor = reactor
        self.result = None

    def test(self):
        return self.result is not None

    def wait(self, waketime):
        if self.result is None:
            self.reactor.clock = max(self.reactor.clock, waketime)
        return self.result


class Reactor:
    NEVER = 9e99
    NOW = 0.0

    def __init__(self):
        self.clock = 10.0

    def monotonic(self):
        return self.clock

    def completion(self):
        return Completion(self)

    def async_complete(self, completion, params):
        completion.result = params


class NozzleMcu(Mcu):
    """Replies as the script says: one entry per command on the wire."""

    def __init__(self, constants):
        super().__init__(constants)
        self.reactor = Reactor()
        self.config_cmds = []
        self.formats = []
        self.wire = []
        self.script = []
        self.callbacks = {}
        self._serial = self
        printer = types.SimpleNamespace(get_reactor=lambda: self.reactor)
        self.get_printer = lambda: printer

    def create_oid(self):
        return 7

    def register_config_callback(self, callback):
        self.config_callback = callback

    def alloc_command_queue(self):
        return object()

    def add_config_cmd(self, cmd):
        self.config_cmds.append(cmd)

    def lookup_command(self, fmt, cq=None):
        self.formats.append(fmt)
        name = fmt.split()[0]
        encoder = types.SimpleNamespace(
            encode=lambda values: (name, tuple(values))
        )
        return types.SimpleNamespace(_cmd=encoder)

    def register_response(self, callback, name, oid):
        self.callbacks[(name, oid)] = callback

    def raw_send_wait_ack(self, cmd, minclock, reqclock, cq):
        self.wire.append(cmd)
        reply = self.script.pop(0)
        if reply is None:
            return
        _name, values = cmd
        callback = self.callbacks[("transparent_response", 7)]
        callback(
            {
                "seq": values[1] + reply.get("seq_offset", 0),
                "read": reply["read"],
                "#sent_time": self.reactor.clock,
            }
        )


def tunnel(constants):
    mcu = NozzleMcu(constants)
    adapter = mc.NozzleTransparentTransportAdapter(mcu)
    mcu.config_callback()
    return mcu, adapter


def test_stock_tunnel_keeps_creality_protocol():
    mcu, adapter = tunnel({})
    assert mcu.config_cmds == ["config_transparent oid=7"]
    assert mcu.formats == [adapter.QUERY_FORMAT]


def test_native_tunnel_configures_usart3_and_sequence():
    mcu, adapter = tunnel(NATIVE)
    assert mcu.config_cmds == [
        "config_transparent oid=7 rx_pin=PB11 tx_pin=PB10"
    ]
    assert mcu.formats == [
        adapter.NATIVE_SEND_FORMAT,
        adapter.NATIVE_QUERY_FORMAT,
    ]
    mcu.script = [{"read": b"\xf7ok"}]
    assert adapter.send(b"pkt", timeout=0.1) == b"\xf7ok"
    assert mcu.wire == [("transparent_send", (7, 1, b"pkt", 100))]


def test_native_lost_reply_is_queried_not_resent():
    mcu, adapter = tunnel(NATIVE)
    # The reply to the send is lost; the first query gets it
    mcu.script = [None, {"read": b"\xf7ok"}]
    assert adapter.send(b"pkt", timeout=0.1) == b"\xf7ok"
    assert mcu.wire == [
        ("transparent_send", (7, 1, b"pkt", 100)),
        ("transparent_query", (7, 1)),
    ]
    assert adapter.stats_status()["responses"] == 1


def test_native_reply_to_another_sequence_is_ignored():
    mcu, adapter = tunnel(NATIVE)
    mcu.script = [{"read": b"old", "seq_offset": -1}, None, None, None]
    assert adapter.send(b"pkt", timeout=0.1) is None
    assert len(mcu.wire) == 1 + adapter.REPLY_QUERIES
    assert mcu.callbacks[("transparent_response", 7)] is None


def test_native_sequence_advances_per_send():
    mcu, adapter = tunnel(NATIVE)
    mcu.script = [{"read": b"a"}, {"read": b"b"}]
    adapter.send(b"one", timeout=0.1)
    adapter.send(b"two", timeout=0.1)
    assert [values[1] for _name, values in mcu.wire] == [1, 2]


# -- motor address pins -------------------------------------------------------


def test_address_pins_follow_the_main_mcu_firmware(monkeypatch):
    made = []
    monkeypatch.setattr(
        mc,
        "MotorPinManager",
        lambda printer, model: made.append(model) or "pins",
    )
    for constants, latch in ((NATIVE, True), ({}, False)):
        control = mc.MotorControl.__new__(mc.MotorControl)
        control.printer = types.SimpleNamespace(
            lookup_object=lambda name, c=constants: Mcu(c)
        )
        control.config_model = "model"
        control.pin_manager = control.address_latch = None
        control._setup_address_pins()
        assert isinstance(control.address_latch, mc.MotorAddressLatch) is latch
        assert (control.pin_manager == "pins") is (not latch)
    assert made == ["model"]


def test_address_latch_brackets_the_block():
    sent = []
    command = types.SimpleNamespace(send_wait_ack=sent.append)

    class Main:
        def lookup_command(self, fmt):
            return command if fmt == mc.LATCH_FORMAT else None

    main = Main()
    steppers = [
        types.SimpleNamespace(
            get_name=lambda n=name: n,
            get_oid=lambda o=oid: o,
            get_mcu=lambda: main,
        )
        for name, oid in (("stepper_x", 3), ("stepper_y", 4), ("stepper_z", 5))
    ]

    class Mutex:
        def __enter__(self):
            sent.append("lock")

        def __exit__(self, *args):
            sent.append("unlock")

    objects = {
        "toolhead": types.SimpleNamespace(
            get_kinematics=lambda: types.SimpleNamespace(
                get_steppers=lambda: steppers
            ),
            wait_moves=lambda: sent.append("wait"),
        ),
        "gcode": types.SimpleNamespace(get_mutex=Mutex),
    }
    latch = mc.MotorAddressLatch(
        types.SimpleNamespace(lookup_object=objects.__getitem__)
    )
    with latch.latched():
        sent.append("discovery")
    # Only X and Y are RS-485 motors on the K2 Pro; Z and Z1 are left out
    none = mc.LATCH_OID_NONE
    assert sent == [
        "lock",
        "wait",
        [0, 3, 4, none, none],
        "discovery",
        [1, 3, 4, none, none],
        "unlock",
    ]


# -- z_align --------------------------------------------------------------------


@pytest.fixture
def z_align(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    monkeypatch.setitem(
        sys.modules, "klippy.mcu", types.ModuleType("klippy.mcu")
    )
    module = importlib.import_module("klippy.extras.z_align")
    za = module.ZAlign.__new__(module.ZAlign)
    za._native = True
    za._toggles_per_step = 1
    za._step_distance = 0.00078125  # K2 Pro Z: 8 mm, 16 microsteps, 64:20
    za.endstop_pin_z = ["PA15"]
    za.retract_dist = 2.0
    za.repeat_tolerance = 0.01
    za.repeat_max = 0.5
    za.retries = 3
    za.zmax = 301.0
    za.rise_distance = 255.0
    za._settle_attempt = 1
    za._last_repeat_mm = [0.0]
    za.reactor = Reactor()
    za.messages = []
    za._say = za.messages.append
    za._force_stop_mcu_z_align = lambda: None

    def fail(msg, request_homing_abort=False):
        za.failed = msg

    za._fail = fail
    return za


def test_native_alignment_measures_the_re_approach_miss(z_align):
    expected = z_align._calc_distance_steps(2.0)
    status = {
        "flag": 1,
        "fast0": 1000,
        "slow0_0": expected + 2,
        "slow1_0": expected - 4,
    }
    tilt, misses = z_align._alignment_result(status)
    step = z_align._step_distance
    assert tilt == 0.0
    assert misses == [[pytest.approx(2 * step)], [pytest.approx(4 * step)]]


def test_native_alignment_within_tolerance_is_prepared(z_align):
    expected = z_align._calc_distance_steps(2.0)
    status = {"flag": 1, "slow0_0": expected, "slow1_0": expected + 1}
    assert z_align._finish_native_attempt(status) == Reactor.NEVER
    assert z_align._state == "prepared"
    assert z_align._target_z == pytest.approx(301.0 - 255.0)
    assert z_align.messages == ["repeatability Z 0.0008 mm"]


def test_native_alignment_retries_then_accepts_up_to_repeat_max(z_align):
    expected = z_align._calc_distance_steps(2.0)
    # 0.039 mm miss: over the tolerance, under repeat_max
    status = {"flag": 1, "slow0_0": expected, "slow1_0": expected + 50}
    assert z_align._finish_native_attempt(status) == Reactor.NOW
    assert z_align._state == "mcu_start" and z_align._settle_attempt == 2
    z_align._settle_attempt = z_align.retries
    assert z_align._finish_native_attempt(status) == Reactor.NEVER
    assert z_align._state == "prepared"
    assert "power-loss resume may be less accurate" in z_align.messages[-1]


def test_native_mcu_error_fails_without_retry(z_align):
    z_align._finish_native_attempt({"flag": 2, "error": 3, "phase": 2})
    assert z_align.failed == (
        "MCU z-align: a bottom switch did not trigger within the Z range"
    )
    assert z_align._settle_attempt == 1
