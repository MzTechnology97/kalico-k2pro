"""Motor parameter API: table selection, bounds, refusals, backup, restore.

Host-only: the reactor, printer and motor clients are fakes and no test sends
a packet.
"""

import configparser
import json
import pathlib
import struct
import sys
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "klippy"))

from extras import motor_control as mc  # noqa: E402

TABLE = {entry.name: entry for entry in mc.MOT2_071_PARAMS}
MOTOR_MAP = json.loads((ROOT / "klippy/extras/motor_map.json").read_text())


class FakeReactor:
    NOW = 0.0
    NEVER = 9999999999.0

    def __init__(self):
        self.now = 100.0
        self.wake = self.NEVER

    def monotonic(self):
        return self.now

    def pause(self, waketime):
        self.now = max(self.now, waketime)
        return self.now

    def register_timer(self, callback):
        return callback

    def update_timer(self, timer, waketime):
        self.wake = waketime


class FakeClient:
    """One motor controller: RAM and flash values by parameter id."""

    def __init__(self, reactor, axis, version):
        self.reactor = reactor
        self.ram = {
            entry.param_id: (
                entry.default_e if axis == "e" else entry.default_xy
            )
            or 0
            for entry in mc.MOT2_071_PARAMS
        }
        self.ram[0] = version
        self.flash = dict(self.ram)
        self.calls = []
        self.fail = set()
        self.ignore_writes = False
        self.get_values = {}
        self.get_error = None
        self.rtt = 0.002

    def _read(self, store, label, param_id, value_type):
        self.calls.append((label, param_id))
        if param_id in self.fail:
            raise RuntimeError("no answer")
        value = store.get(param_id)
        if value_type is None and value is not None:
            # a 32-bit integer: the caller decodes the raw bytes
            return {"value": 0.0, "payload_hex": struct.pack("<I", value).hex()}
        return {"value": value, "payload_hex": ""}

    def sys_param_read(self, addr, param_id, *, value_type=None, **_kw):
        return self._read(self.ram, "read", param_id, value_type)

    def flash_param_read(self, addr, param_id, *, value_type=None, **_kw):
        return self._read(self.flash, "flash_read", param_id, value_type)

    def sys_param_write(self, addr, param_id, value, **_kw):
        self.calls.append(("write", param_id, value))
        if not self.ignore_writes:
            self.ram[param_id] = value
        return {}

    def sys_param_apply(self, addr, **_kw):
        self.calls.append(("apply",))
        return {}

    def get_value(self, addr, index, *, timeout, attempts, fmt):
        self.calls.append(("get", index, fmt))
        self.reactor.now += self.rtt
        if self.get_error is not None:
            raise self.get_error
        return self.get_values.get(index, 0.0)

    def writes(self):
        return [call[1:] for call in self.calls if call[0] == "write"]


class FakeToolhead:
    def __init__(self):
        self.homed = "xyz"
        self.waited = 0
        self.lookahead_empty = True
        self.on_wait = None

    def wait_moves(self):
        self.waited += 1
        if self.on_wait:
            self.on_wait()

    def check_busy(self, eventtime):
        return 0.0, 0.0, self.lookahead_empty

    def get_status(self, eventtime):
        return {"homed_axes": self.homed}

    def get_kinematics(self):
        return self

    def clear_homing_state(self, axes):
        self.homed = "".join(a for a in self.homed if a not in axes)


class Harness:
    def __init__(self, tmp_path, version=mc.MOT2_071_PARAM_VERSION):
        self.reactor = FakeReactor()
        self.toolhead = FakeToolhead()
        self.print_stats = SimpleNamespace(state="standby")
        self.shutdown = False
        self.homing = False
        self.protection = {}
        self.config_dir = tmp_path
        objects = {"toolhead": self.toolhead, "print_stats": self.print_stats}
        control = self.control = mc.MotorControl.__new__(mc.MotorControl)
        control.reactor = self.reactor
        control.printer = SimpleNamespace(
            lookup_object=lambda name, default=None: objects.get(name, default),
            is_shutdown=lambda: self.shutdown,
            get_start_args=lambda: {"config_file": str(tmp_path / "p.cfg")},
        )
        control.registry = mc.MotorParamRegistry(
            json.loads(json.dumps(MOTOR_MAP))
        )
        self.clients = {
            axis: FakeClient(self.reactor, axis, version)
            for axis in mc.ALL_AXES
        }
        targets = {
            axis: mc.MotorAxisTarget(
                axis, control.registry.axis_addr[axis], self.clients[axis]
            )
            for axis in mc.ALL_AXES
        }
        control.axes = SimpleNamespace(target=targets.__getitem__)
        control._startup_complete = True
        control.is_ready = True
        control.motor_params_init = True
        control._fault_cleanup_pending = False
        control.motor_fault_detail = {}
        control.is_check_cut_pos_start = False
        control._is_homing_context_active = lambda: self.homing
        control._wait_protection_channel = lambda axis: None
        control._query_protection_axes = lambda axes, data, timeout, source: {
            "source": source,
            "axes": self.protection,
        }
        control._init_param_api()

    def backups(self):
        return sorted((self.config_dir / "motor_params").glob("*.json"))


@pytest.fixture
def h(tmp_path):
    return Harness(tmp_path)


def code_of(excinfo):
    return excinfo.value.code


# --- the K2 Pro table ---------------------------------------------------------


def test_table_matches_the_firmware_registry():
    ids = [entry.param_id for entry in mc.MOT2_071_PARAMS]
    assert len(ids) == len(set(ids)) == 78
    assert len(TABLE) == 78
    for axis in ("x", "y", "e"):
        by_id = {
            item["value_id"]: item
            for key, item in MOTOR_MAP[axis].items()
            if not key.startswith("_")
        }
        # 227 is the one id of this firmware the K2 Plus map does not have
        assert set(ids) - set(by_id) == {227}
        for entry in mc.MOT2_071_PARAMS:
            if entry.param_id in by_id:
                assert by_id[entry.param_id]["value_type"] == entry.value_type


def test_writable_entries_have_bounds_that_hold_their_defaults():
    writable = [entry for entry in mc.MOT2_071_PARAMS if entry.writable]
    assert {entry.level for entry in writable} == {
        "standard",
        "experimental",
        "expert",
    }
    for entry in writable:
        # the write path serialises these types only, through motor_map.json
        assert entry.value_type in ("float", "uint16_t", "int16_t")
        assert entry.param_id != 227
        assert entry.minval <= entry.default_xy <= entry.maxval, entry.name
    for name in (
        "protect_en",
        "protect_continuous_overcurrent_A",
        "motor_R",
        "stall_mode",
        "step_subdivision",
    ):
        assert not TABLE[name].writable
    # the current limit may be lowered, never raised above the stock 5.5 A
    assert TABLE["fwc_I_max"].maxval == TABLE["fwc_I_max"].default_xy == 5.5


def test_shipped_overrides_are_inside_the_bounds(h):
    """A boot value outside its bounds could not be restored."""
    text = (ROOT / "config/k2/macros/motor_control.cfg").read_text()
    parser = configparser.ConfigParser(
        inline_comment_prefixes=("#",), delimiters=(":",), strict=False
    )
    parser.read_string(text)
    applied = h.control.registry.apply_config_overrides(
        dict(parser["motor_control"])
    )
    assert len(applied) >= 30
    checked = 0
    for axis in mc.PARAM_WRITE_AXES:
        for entry in h.control._param_entries(axis):
            param = h.control.registry.by_axis_id.get((axis, entry.param_id))
            if entry.writable and param.override_active:
                boot = h.control._param_boot_value(axis, entry)
                assert (
                    mc.check_param_write(entry, axis, boot, experimental=True)
                    == boot
                )
                checked += 1
    assert checked == 28


def test_k2_pro_table_is_selected_by_the_reported_version(h):
    entries = h.control._param_entries("x")
    assert entries is mc.MOT2_071_PARAMS
    status = h.control._param_status(0.0)["axes"]["x"]
    assert status["firmware"] == "mot2_002_071"
    assert status["param_version"] == 583
    assert status["writable"] is True
    assert h.control._param_status(0.0)["axes"]["e"]["writable"] is False


def test_081_table_is_the_071_table_without_id_204(tmp_path):
    h = Harness(tmp_path, version=587)
    entries = h.control._param_entries("y")
    assert entries is mc.MOT2_081_PARAMS
    assert [e.param_id for e in entries] == [
        e.param_id for e in mc.MOT2_071_PARAMS if e.param_id != 204
    ]
    assert h.control._param_status(0.0)["axes"]["y"]["firmware"] == (
        "mot2_002_081"
    )
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control._param_lookup("y", "com_char_cmd_support")
    assert code_of(excinfo) == "unknown_param"
    h.control.param_set(("y",), "pos_kp", 280)
    assert h.clients["y"].writes() == [(70, 280.0)]
    assert set(h.control.param_api_info["tables"]) == {
        "mot2_002_071",
        "mot2_002_081",
    }


def test_other_firmware_keeps_the_motor_map_and_is_read_only(tmp_path):
    h = Harness(tmp_path, version=518)
    entries = h.control._param_entries("x")
    assert len(entries) == 227
    assert not any(entry.writable for entry in entries)
    h.control.param_dump(("x",))
    status = h.control._param_status(0.0)["axes"]["x"]
    assert status["firmware"] is None and status["writable"] is False
    assert status["values"]["controller_pos_loop_pid_param_kp"] == 300.0
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "controller_pos_loop_pid_param_kp", 250)
    assert code_of(excinfo) == "unsupported_firmware"
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_restore(("x",))
    assert code_of(excinfo) == "unsupported_firmware"
    assert h.clients["x"].writes() == []


def test_version_read_failure_is_reported(h):
    h.clients["y"].fail.add(0)
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control._param_entries("y")
    assert code_of(excinfo) == "read_failed"


@pytest.mark.parametrize(
    "token", ["pos_kp", "POS_KP", "70", "controller_pos_loop_pid_param_kp",
              "x_controller_pos_loop_pid_param_kp"],
)  # fmt: skip
def test_lookup_accepts_name_id_and_map_key(h, token):
    assert h.control._param_lookup("x", token) is TABLE["pos_kp"]


def test_lookup_of_an_id_the_firmware_does_not_have(h):
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control._param_lookup("x", "71")
    assert code_of(excinfo) == "unknown_param"


# --- bounds and the allow-list ------------------------------------------------


@pytest.mark.parametrize(
    "axis,name,value,experimental,code",
    [
        ("e", "pos_kp", 300, False, "axis_read_only"),
        ("x", "protect_continuous_overcurrent_A", 3.0, True, "not_writable"),
        ("x", "fwc_I_max", 4.0, False, "needs_experimental"),
        ("x", "fwc_I_max", 5.6, True, "out_of_bounds"),
        ("x", "fwc_I_max", 1.9, True, "out_of_bounds"),
        ("x", "protect_en", 0, True, "not_writable"),
        ("x", "cur_kp", 2.5, False, "needs_experimental"),
        ("x", "leso_z3k", 0.5, False, "needs_experimental"),
        ("x", "pos_kp", "abc", False, "bad_value"),
        ("x", "pos_kp", None, False, "bad_value"),
        ("x", "pos_kp", "nan", False, "bad_value"),
        ("x", "pos_kp", "inf", False, "bad_value"),
        ("x", "zazen_en", 0.5, False, "bad_value"),
        ("x", "pos_kp", 149.9, False, "out_of_bounds"),
        ("x", "pos_kp", 450.1, False, "out_of_bounds"),
        ("y", "zazen_en", 2, False, "out_of_bounds"),
        ("y", "cur_ki", 261, True, "out_of_bounds"),
    ],
)
def test_check_param_write_refuses(axis, name, value, experimental, code):
    with pytest.raises(mc.MotorParamError) as excinfo:
        mc.check_param_write(TABLE[name], axis, value, experimental)
    assert code_of(excinfo) == code
    assert str(excinfo.value).startswith(code + ": ")


def test_check_param_write_accepts_the_bounds_themselves():
    assert mc.check_param_write(TABLE["pos_kp"], "x", "150") == 150.0
    assert mc.check_param_write(TABLE["pos_kp"], "y", 450) == 450.0
    assert mc.check_param_write(TABLE["zazen_en"], "x", "1.0") == 1
    assert mc.check_param_write(TABLE["cur_kp"], "x", 3.25, True) == 3.25


def test_a_refused_value_reaches_no_motor(h):
    for name, value in (("pos_kp", 451), ("motor_R", 0.8), ("cur_kp", 2.6)):
        with pytest.raises(mc.MotorParamError):
            h.control.param_set(("x", "y"), name, value)
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("e",), "pos_kp", 150)
    assert code_of(excinfo) == "axis_read_only"
    for client in h.clients.values():
        assert client.writes() == []
    assert h.backups() == []
    assert h.toolhead.homed == "xyz"


# --- idle and standstill ------------------------------------------------------


def _printing(h):
    h.print_stats.state = "printing"


def _paused(h):
    h.print_stats.state = "paused"


def _homing(h):
    h.homing = True


def _fault(h):
    h.control.motor_fault_detail = {"x": {"active": True}}


def _fault_cleanup(h):
    h.control._fault_cleanup_pending = True


def _cut_check(h):
    h.control.is_check_cut_pos_start = True


def _not_ready(h):
    h.control.is_ready = False


def _shutdown(h):
    h.shutdown = True


@pytest.mark.parametrize(
    "block,reason",
    [
        (_printing, "printing"),
        (_paused, "paused"),
        (_homing, "homing"),
        (_fault, "motor_fault"),
        (_fault_cleanup, "motor_fault"),
        (_cut_check, "cut_check"),
        (_not_ready, "motor_not_ready"),
        (_shutdown, "shutdown"),
    ],
)
def test_write_and_restore_are_refused_when_not_idle(h, block, reason):
    block(h)
    assert reason in h.control._param_status(0.0)["write_blockers"]
    for call in (
        lambda: h.control.param_set(("x",), "pos_kp", 250),
        lambda: h.control.param_restore(("x", "y")),
    ):
        with pytest.raises(mc.MotorParamError) as excinfo:
            call()
        assert code_of(excinfo) == "busy"
        assert reason in str(excinfo.value)
    assert h.clients["x"].calls == []
    assert h.toolhead.waited == 0


def test_write_is_refused_when_the_toolhead_still_moves(h):
    h.toolhead.lookahead_empty = False
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "pos_kp", 250)
    assert code_of(excinfo) == "busy"
    assert h.toolhead.waited == 1
    assert h.clients["x"].writes() == []
    assert h.toolhead.homed == "xyz"


def test_write_is_refused_when_a_print_starts_while_it_waits(h):
    h.toolhead.on_wait = lambda: _printing(h)
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "pos_kp", 250)
    assert code_of(excinfo) == "busy"
    assert h.clients["x"].writes() == []


def test_dump_is_refused_while_printing(h):
    _printing(h)
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_dump(("x",))
    assert code_of(excinfo) == "busy"
    assert h.clients["x"].calls == []


# --- write, backup, restore ---------------------------------------------------


def test_first_write_saves_a_backup_then_writes_ram_only(h):
    start = h.reactor.now
    result = h.control.param_set(("x",), "pos_kp", "250")
    client = h.clients["x"]

    (backup,) = h.backups()
    saved = json.loads(backup.read_text())
    assert saved["reason"] == "before_first_write"
    params = {item["name"]: item for item in saved["axes"]["x"]["params"]}
    assert len(params) == 78
    assert params["pos_kp"] == {
        "id": 70,
        "name": "pos_kp",
        "key": "controller_pos_loop_pid_param_kp",
        "type": "float",
        "ram": 300.0,
        "flash": 300.0,
        "boot": 300.0,
        "error": None,
    }
    assert saved["axes"]["x"]["firmware"] == "mot2_002_071"

    # the whole backup is read before the one write, and nothing is flashed
    write_at = client.calls.index(("write", 70, 250.0))
    assert ("flash_read", 227) in client.calls[:write_at]
    assert client.calls[write_at:] == [
        ("write", 70, 250.0),
        ("apply",),
        ("read", 70),
    ]
    assert h.clients["y"].calls == []
    assert h.toolhead.waited == 1
    assert h.reactor.now - start >= mc.PARAM_WRITE_SETTLE

    (record,) = result["writes"]
    assert (record["from"], record["to"], record["readback"]) == (
        300.0,
        250.0,
        250.0,
    )
    assert record["verified"] is True and result["rehome_required"] is True

    status = h.control._param_status(0.0)
    assert status["rehome_pending"] is True
    assert h.toolhead.homed == "z"
    x = status["axes"]["x"]
    assert x["values"]["pos_kp"] == 250.0
    assert x["boot"]["pos_kp"] == 300.0
    assert x["changed"] == {"pos_kp": {"boot": 300.0, "value": 250.0}}
    assert x["backup_file"] == str(backup)
    assert status["writes"][-1]["name"] == "pos_kp"
    json.dumps(status, allow_nan=False)
    # klippy compares status objects: a new one every call
    assert h.control._param_status(0.0)["axes"] is not status["axes"]

    h.toolhead.homed = "xyz"
    assert h.control._param_status(0.0)["rehome_pending"] is False

    # one backup per session and axis
    h.control.param_set(("x",), "pos_kp", 260)
    assert len(h.backups()) == 1


def test_a_write_to_both_axes_backs_up_both(h):
    h.control.param_set(("x", "y"), "zazen_en", 0)
    assert [c.writes() for c in (h.clients["x"], h.clients["y"])] == [
        [(217, 0)],
        [(217, 0)],
    ]
    assert h.control._param_axes["x"]["backup_file"]
    assert h.control._param_axes["y"]["backup_file"]


def test_no_backup_no_write(h):
    (h.config_dir / "motor_params").write_text("not a directory")
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "pos_kp", 250)
    assert code_of(excinfo) == "backup_failed"
    assert h.clients["x"].writes() == []
    assert h.toolhead.homed == "xyz"


def test_no_write_when_the_axis_stops_answering_the_backup(h):
    h.clients["x"].fail.update({70, 86})
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "leso_b0k", 1.2)
    assert code_of(excinfo) == "read_failed"
    assert h.clients["x"].writes() == []


def test_restore_writes_the_boot_values_back(h):
    h.control.param_set(("x",), "pos_kp", 250)
    h.control.param_set(("x",), "spd_ki", 7.0)
    h.control.param_set(("y",), "pos_kp", 350)
    h.toolhead.homed = "xyz"

    result = h.control.param_restore(("x", "y"))
    assert sorted(
        (rec["axis"], rec["name"], rec["to"]) for rec in result["writes"]
    ) == [("x", "pos_kp", 300.0), ("x", "spd_ki", 6.0), ("y", "pos_kp", 300.0)]
    assert result["skipped"] == [] and result["rehome_required"] is True
    assert h.clients["x"].ram[70] == 300.0
    assert h.clients["x"].ram[87] == 6.0
    assert h.clients["y"].ram[70] == 300.0
    assert h.toolhead.homed == "z"
    status = h.control._param_status(0.0)
    assert status["axes"]["x"]["changed"] == {}
    assert status["axes"]["y"]["changed"] == {}
    assert {rec["source"] for rec in status["writes"]} == {"set", "restore"}

    # nothing differs any more: no write, no re-home
    h.toolhead.homed = "xyz"
    writes = len(h.clients["x"].writes())
    again = h.control.param_restore(("x", "y"))
    assert again["writes"] == [] and again["rehome_required"] is False
    assert len(h.clients["x"].writes()) == writes
    assert h.toolhead.homed == "xyz"


def test_boot_value_is_the_config_override_when_there_is_one(h):
    param = h.control.registry.by_axis_id[("x", 86)]
    param.override_active = True
    param.override_value = "0.032"
    # start-up wrote the override to RAM; the flash still holds 0.028
    h.clients["x"].ram[86] = 0.032
    h.control.param_set(("x",), "spd_kp", 0.04)
    assert h.control._param_status(0.0)["axes"]["x"]["changed"] == {
        "spd_kp": {"boot": 0.032, "value": 0.04}
    }
    result = h.control.param_restore(("x",))
    assert [(rec["name"], rec["to"]) for rec in result["writes"]] == [
        ("spd_kp", 0.032)
    ]


def test_restore_works_after_a_kalico_restart(h, tmp_path):
    """No session state is needed: RAM is compared with the boot values."""
    h.clients["x"].ram[70] = 250.0
    result = h.control.param_restore(("x",))
    assert [(rec["name"], rec["to"]) for rec in result["writes"]] == [
        ("pos_kp", 300.0)
    ]


def test_restore_never_writes_a_boot_value_outside_the_bounds(h):
    h.clients["x"].flash[70] = 900.0
    h.clients["x"].ram[70] = 300.0
    h.clients["x"].ram[87] = 7.0
    result = h.control.param_restore(("x",))
    assert [rec["name"] for rec in result["writes"]] == ["spd_ki"]
    (skipped,) = result["skipped"]
    assert skipped["name"] == "pos_kp"
    assert skipped["reason"].startswith("out_of_bounds")
    assert h.clients["x"].ram[70] == 300.0


def test_a_write_that_does_not_read_back_fails_and_still_unhomes(h):
    h.clients["x"].ignore_writes = True
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "pos_kp", 250)
    assert code_of(excinfo) == "verify_failed"
    status = h.control._param_status(0.0)
    assert status["rehome_pending"] is True and h.toolhead.homed == "z"
    assert status["writes"][-1]["verified"] is False
    assert status["axes"]["x"]["values"]["pos_kp"] == 300.0


def test_a_fault_after_the_write_is_an_error(h):
    h.protection = {"x": {"active": True, "error_code": 256, "warning_code": 0}}
    with pytest.raises(mc.MotorParamError) as excinfo:
        h.control.param_set(("x",), "pos_kp", 250)
    assert code_of(excinfo) == "motor_fault"
    assert h.control._param_status(0.0)["rehome_pending"] is True


def test_32_bit_parameters_are_decoded_in_a_dump(h):
    h.clients["x"].ram[191] = 0x00010002
    h.control.param_dump(("x", "e"), save=True, reason="dump")
    state = h.control._param_axes["x"]
    assert state["values"]["protect_err_code_backup"] == 0x00010002
    assert state["flash"]["protect_err_code_backup"] == 0
    assert h.control._param_axes["e"]["values"]["pos_kp"] == 150.0
    (backup,) = h.backups()
    assert backup.name.endswith("-xe.json")
    assert set(json.loads(backup.read_text())["axes"]) == {"x", "e"}
    assert "protect_err_code_backup: RAM=" in h.control._param_dump_text("x")


# --- G-code -------------------------------------------------------------------


class GcodeError(Exception):
    pass


class FakeGcmd:
    error = GcodeError

    def __init__(self, **params):
        self.params = {key: str(value) for key, value in params.items()}
        self.responses = []

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, minval=None, maxval=None):
        return int(self.params.get(name, default))

    def get_float(self, name, default=None, minval=None, maxval=None):
        return float(self.params.get(name, default))

    def respond_info(self, text):
        self.responses.append(text)


def test_commands_report_values_and_error_codes(h):
    gcmd = FakeGcmd(AXIS="E", PARAM="pos_kp")
    h.control.cmd_MOTOR_PARAM_GET(gcmd)
    assert gcmd.responses == ["E pos_kp (id 70): RAM=150.0 flash=150.0 1/s"]

    gcmd = FakeGcmd(AXIS="XY", PARAM="pos_kp", VALUE=250)
    h.control.cmd_MOTOR_PARAM_SET(gcmd)
    text = "\n".join(gcmd.responses)
    assert "X backup before the first write" in text
    assert "Y pos_kp: 300.0 -> 250.0 (read back 250.0)" in text
    assert "G28 X Y" in text

    with pytest.raises(GcodeError, match="MOTOR_PARAM_SET: out_of_bounds: "):
        h.control.cmd_MOTOR_PARAM_SET(
            FakeGcmd(AXIS="X", PARAM="pos_kp", VALUE=9)
        )
    with pytest.raises(GcodeError, match="MOTOR_PARAM_SET: axis_read_only: "):
        h.control.cmd_MOTOR_PARAM_SET(
            FakeGcmd(AXIS="E", PARAM="pos_kp", VALUE=9)
        )
    with pytest.raises(GcodeError, match="MOTOR_PARAM_GET: bad_axis: "):
        h.control.cmd_MOTOR_PARAM_GET(FakeGcmd(AXIS="XY", PARAM="pos_kp"))
    with pytest.raises(GcodeError, match="MOTOR_PARAM_DUMP: unsupported AXIS"):
        h.control.cmd_MOTOR_PARAM_DUMP(FakeGcmd(AXIS="Z"))
    with pytest.raises(GcodeError, match="MOTOR_PARAM_GET: unknown_param: "):
        h.control.cmd_MOTOR_PARAM_GET(FakeGcmd(AXIS="X", PARAM="nope"))

    gcmd = FakeGcmd()
    h.control.cmd_MOTOR_PARAM_RESTORE(gcmd)
    assert "X pos_kp: 250.0 -> 300.0 (read back 300.0)" in gcmd.responses


def test_status_table_lists_bounds_for_tools(h):
    info = h.control.param_api_info
    table = info["tables"]["mot2_002_071"]
    assert table["param_version"] == 583
    assert table["params"]["pos_kp"] == {
        "id": 70,
        "key": "controller_pos_loop_pid_param_kp",
        "type": "float",
        "unit": "1/s",
        "default": {"xy": 300.0, "e": 150.0},
        "writable": True,
        "min": 150,
        "max": 450,
        "level": "standard",
    }
    assert info["write_axes"] == ["x", "y"]
    assert info["telemetry_signals"]["encoder_multi_turn"] == {
        "index": 16,
        "unit": "counts",
        "type": "int",
    }
    json.dumps(info, allow_nan=False)


# --- telemetry ----------------------------------------------------------------


def run_sampler(h, limit=100000):
    sampler = h.control.telemetry
    for _ in range(limit):
        if sampler.state != "running":
            return
        wake = sampler._poll(h.reactor.now)
        if wake != h.reactor.NEVER:
            h.reactor.now = max(h.reactor.now, wake)
    raise AssertionError("sampler did not stop")


def test_telemetry_reports_the_measured_rate(h):
    h.clients["x"].get_values = {8: 0.25, 16: -7}
    sampler = h.control.telemetry
    sampler.start(("x",), ["iq_fdb", "Encoder_Multi_Turn"], 1.0, 100.0)
    assert h.reactor.wake == h.reactor.NOW
    run_sampler(h)
    status = sampler.get_status()
    assert status["state"] == "done"
    assert status["plan"] == ["x:iq_fdb", "x:encoder_multi_turn"]
    assert status["samples"] == 100
    assert status["rate_hz"] == pytest.approx(100.0, abs=1.5)
    assert status["rtt_ms"] == {"min": 2.0, "avg": 2.0, "max": 2.0}
    assert status["last"] == {"x": {"iq_fdb": 0.25, "encoder_multi_turn": -7}}
    assert ("get", 16, "<i") in h.clients["x"].calls
    assert ("get", 8, "<f") in h.clients["x"].calls
    json.dumps(status, allow_nan=False)


def test_telemetry_rate_is_bounded_by_the_answer_time(h):
    h.clients["y"].rtt = 0.004
    sampler = h.control.telemetry
    sampler.start(("y",), ["pos_fdb"], 1.0, 1000.0)
    run_sampler(h)
    status = sampler.get_status()
    assert status["requested_rate"] == 1000.0
    assert status["rate_hz"] == pytest.approx(250.0, abs=2.0)


def test_telemetry_csv(h, tmp_path):
    sampler = h.control.telemetry
    sampler.start(("x", "y"), ["spd_fdb"], 0.1, 100.0)
    run_sampler(h)
    path = sampler.write_csv(tmp_path / "t.csv")
    lines = pathlib.Path(path).read_text().splitlines()
    assert lines[0] == "#time,print_time,rtt,axis,signal,value"
    assert len(lines) == 1 + len(sampler.samples)
    assert lines[1].split(",")[3:] == ["x", "spd_fdb", "0.0"]
    assert lines[2].split(",")[3] == "y"
    assert sampler.get_status()["file"] == path


def test_telemetry_start_refusals(h):
    sampler = h.control.telemetry
    with pytest.raises(mc.MotorParamError) as excinfo:
        sampler.start(("x",), ["torque"])
    assert code_of(excinfo) == "unknown_signal"
    _printing(h)
    with pytest.raises(mc.MotorParamError) as excinfo:
        sampler.start(("x",), ["all"])
    assert code_of(excinfo) == "busy"
    h.print_stats.state = "standby"
    h.control.is_ready = False
    with pytest.raises(mc.MotorParamError) as excinfo:
        sampler.start(("x",), ["all"])
    assert code_of(excinfo) == "motor_not_ready"
    h.control.is_ready = True
    sampler.start(("x",), ["all"])
    assert len(sampler.plan) == len(mc.MOT2_GET_SIGNALS)
    assert {item[2] for item in sampler.plan}.isdisjoint({0, 11, 12, 13})
    assert max(item[2] for item in sampler.plan) <= 18
    with pytest.raises(mc.MotorParamError) as excinfo:
        sampler.start(("x",), ["all"])
    assert code_of(excinfo) == "busy"
    assert h.clients["x"].calls == []


def test_telemetry_stops_when_a_print_starts(h):
    sampler = h.control.telemetry
    sampler.start(("x",), ["iq_fdb"], 10.0, 100.0)
    sampler._poll(h.reactor.now)
    _printing(h)
    assert sampler._poll(h.reactor.now) == h.reactor.NEVER
    assert sampler.state == "aborted"
    assert len(sampler.samples) == 1


def test_telemetry_gives_up_on_a_silent_motor(h):
    h.clients["x"].get_error = RuntimeError("timeout")
    sampler = h.control.telemetry
    sampler.start(("x",), ["iq_fdb"], 10.0, 100.0)
    run_sampler(h)
    status = sampler.get_status()
    assert status["state"] == "failed"
    assert status["errors"] == sampler.MAX_ERRORS
    assert status["samples"] == 0 and status["rtt_ms"] is None


def test_telemetry_waits_for_a_busy_channel(h):
    h.clients["e"].get_error = mc.TransportBusyError("busy")
    sampler = h.control.telemetry
    sampler.start(("e",), ["mcu_temperature"], 1.0, 100.0)
    wake = sampler._poll(h.reactor.now)
    assert wake == pytest.approx(h.reactor.now + mc.POLL_BUSY_RETRY)
    assert sampler.get_status()["busy"] == 1
    assert sampler.get_status()["errors"] == 0


def test_a_request_that_outlives_a_restart_keeps_the_timer(h):
    sampler = h.control.telemetry
    client = h.clients["x"]
    sampler.start(("x",), ["iq_fdb"], 10.0, 100.0)

    def restart_then_answer(addr, index, **_kw):
        sampler.stop()
        sampler.start(("x",), ["spd_fdb"], 10.0, 100.0)
        return 1.0

    client.get_value = restart_then_answer
    assert sampler._poll(h.reactor.now) == h.reactor.NOW
    assert sampler.samples == [] and sampler.state == "running"
    sampler.stop()
    assert sampler._poll(h.reactor.now) == h.reactor.NEVER


def test_get_value_decodes_integers():
    client = mc.MotorFirmwareClient.__new__(mc.MotorFirmwareClient)
    answer = {"payload": struct.pack("<i", -42)}
    client._acked_command = lambda *args, **kw: ({}, answer)
    assert client.get_value(0x81, 16, fmt="<i") == -42
    answer["payload"] = struct.pack("<f", 1.5)
    assert client.get_value(0x81, 5) == 1.5
