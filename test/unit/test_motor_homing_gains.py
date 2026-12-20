"""Soft spd_kp while X/Y home, and the wider bounds that need it.

Host-only, on the fakes of test_motor_param_api: no test sends a packet.
"""

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from test_motor_param_api import TABLE, Harness, code_of, mc  # noqa: E402

SPD_KP = TABLE["spd_kp"].param_id
OVERRIDES = {
    "x_controller_spd_loop_pid_param_kp": "0.05",
    "y_controller_spd_loop_pid_param_kp": "0.05",
}


class ConfigError(Exception):
    pass


class FakeConfig:
    error = ConfigError

    def __init__(self, options):
        self.options = options

    def getfloat(self, option, default, minval=None, maxval=None):
        if option not in self.options:
            return default
        value = float(self.options[option])
        if not minval <= value <= maxval:
            raise ConfigError("%s out of range" % (option,))
        return value


class CommandError(Exception):
    pass


class Rig(Harness):
    def __init__(self, tmp_path, options=None, overrides=OVERRIDES):
        super().__init__(tmp_path, version=mc.MOT2_081_PARAM_VERSION)
        control = self.control
        self.messages = []
        self.events = []
        self.stall_calls = []
        self.stall_error = None
        self.session_axes = ("X", "Y")
        objects = {
            "homing": type(
                "H", (), {"get_session_axes": lambda _s: self.session_axes}
            )(),
            "toolhead": self.toolhead,
            "print_stats": self.print_stats,
            "gcode": type("G", (), {"respond_raw": self.messages.append})(),
        }
        control.printer.lookup_object = lambda name, default=None: objects.get(
            name, default
        )
        control.printer.command_error = CommandError
        control._record_event = lambda kind, axis, **f: self.events.append(
            (kind, axis, f)
        )
        control.axes.set_homing_stall_mode = self._stall
        control.registry.apply_config_overrides(dict(overrides))
        for axis in ("x", "y"):
            self.clients[axis].ram[SPD_KP] = 0.05
        if options is None:
            options = {"x_homing_spd_kp": "0.032", "y_homing_spd_kp": "0.03"}
        control._init_homing_gains(FakeConfig(options))

    def _stall(self, mode, timeout):
        self.stall_calls.append((mode, self.ram("x"), self.ram("y")))
        if self.stall_error is not None:
            raise self.stall_error
        return {"mode": "stall%d" % mode}

    def ram(self, axis):
        return self.clients[axis].ram[SPD_KP]

    def spd_writes(self, axis):
        return [v for pid, v in self.clients[axis].writes() if pid == SPD_KP]


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


# --- bounds ---------------------------------------------------------------------


def test_wider_bounds():
    check = mc.check_param_write
    assert check(TABLE["leso_wp"], "x", 10000, True) == 10000
    assert check(TABLE["leso_ws"], "y", 10000, True) == 10000
    assert check(TABLE["cur_kp"], "x", 4.0, True) == 4.0
    for name, value in (("leso_wp", 10001), ("leso_ws", 10001),
                        ("cur_kp", 4.01), ("spd_kp", 0.061)):  # fmt: skip
        with pytest.raises(mc.MotorParamError) as excinfo:
            check(TABLE[name], "x", value, True)
        assert code_of(excinfo) == "out_of_bounds"


def test_spd_kp_above_006_needs_soft_homing_on_that_axis(tmp_path):
    rig = Rig(tmp_path, options={"x_homing_spd_kp": "0.032"})
    rig.control.param_set(("x",), "spd_kp", 0.08)
    assert rig.ram("x") == 0.08
    rig.toolhead.homed = "xyz"
    with pytest.raises(mc.MotorParamError) as excinfo:
        rig.control.param_set(("y",), "spd_kp", 0.07)
    assert code_of(excinfo) == "out_of_bounds"
    with pytest.raises(mc.MotorParamError) as excinfo:
        rig.control.param_set(("x",), "spd_kp", 0.081)
    assert "0.015..0.08" in str(excinfo.value)
    assert "[0.015..0.08 standard]" in rig.control._param_dump_text("x")
    gcmd = type(
        "C",
        (),
        {
            "get": lambda _s, k, d=None: {"AXIS": "X", "PARAM": "spd_kp"}.get(
                k, d
            ),
            "respond_info": lambda _s, text: rig.messages.append(text),
        },
    )()
    rig.control.cmd_MOTOR_PARAM_GET(gcmd)
    assert "[0.015..0.08 standard]" in rig.messages[-1]


def test_without_the_option_nothing_changes(tmp_path):
    rig = Rig(tmp_path, options={})
    with pytest.raises(mc.MotorParamError):
        rig.control.param_set(("x",), "spd_kp", 0.07)
    rig.control.set_homing_stall_mode(1)
    rig.control.set_homing_stall_mode(2)
    assert rig.clients["x"].writes() == rig.clients["y"].writes() == []
    assert [mode for mode, _x, _y in rig.stall_calls] == [1, 2]


# --- configuration ----------------------------------------------------------------


def test_option_needs_the_startup_override(tmp_path):
    with pytest.raises(ConfigError, match="x_controller_spd_loop_pid_param_kp"):
        Rig(tmp_path, overrides={})


def test_option_is_bounded_by_the_table(tmp_path):
    with pytest.raises(ConfigError):
        Rig(tmp_path, options={"x_homing_spd_kp": "0.07"})


# --- one G28 session --------------------------------------------------------------


def test_soft_gains_bracket_the_stall_mode_and_keep_homed_axes(rig):
    rig.control.set_homing_stall_mode(1)
    # soft values are in before stall mode 1 goes out
    assert rig.stall_calls == [(1, 0.032, 0.03)]
    assert rig.control._homing_saved == {
        "x": {"spd_kp": 0.05},
        "y": {"spd_kp": 0.05},
    }
    rig.control.set_homing_stall_mode(2)
    assert rig.stall_calls[-1] == (2, 0.032, 0.03)
    assert rig.ram("x") == rig.ram("y") == 0.05
    assert rig.spd_writes("x") == [0.032, 0.05]
    assert rig.toolhead.homed == "xyz"
    assert rig.control._homing_saved == {}
    status = rig.control._param_status(0.0)
    assert status["rehome_pending"] is False
    assert status["homing_gains"]["config"]["x"] == {"spd_kp": 0.032}
    assert [w["source"] for w in status["writes"]] == [
        "homing_soft",
        "homing_soft",
        "homing_restore",
        "homing_restore",
    ]


def test_a_z_only_session_leaves_the_xy_drives_alone(rig):
    rig.session_axes = ("Z",)
    rig.control.set_homing_stall_mode(1)
    rig.control.set_homing_stall_mode(2)
    assert rig.clients["x"].writes() == rig.clients["y"].writes() == []
    assert [mode for mode, _x, _y in rig.stall_calls] == [1, 2]
    rig.session_axes = ("X", "Y", "Z")
    rig.control.set_homing_stall_mode(1)
    rig.control.set_homing_stall_mode(2)
    assert rig.spd_writes("x") == [0.032, 0.05]


def test_homing_writes_pass_the_homing_and_print_blockers(rig):
    rig.homing = True
    rig.print_stats.state = "printing"
    rig.control.set_homing_stall_mode(1)
    rig.control.set_homing_stall_mode(2)
    assert rig.spd_writes("y") == [0.03, 0.05]


def test_restore_puts_back_a_value_set_by_hand(rig):
    rig.control.param_set(("x",), "spd_kp", 0.055)
    rig.toolhead.homed = "xyz"
    rig.control.set_homing_stall_mode(1)
    rig.control.set_homing_stall_mode(2)
    assert rig.ram("x") == 0.055


def test_restore_runs_when_the_session_ends_in_a_failure(rig):
    rig.control.set_homing_stall_mode(1)
    rig.stall_error = RuntimeError("stall mode packet lost")
    with pytest.raises(RuntimeError):
        rig.control.set_homing_stall_mode(2)
    assert rig.ram("x") == rig.ram("y") == 0.05


def test_a_failed_stall_mode_1_restores_at_once(rig):
    rig.stall_error = RuntimeError("no answer")
    with pytest.raises(RuntimeError):
        rig.control.set_homing_stall_mode(1)
    assert rig.ram("x") == rig.ram("y") == 0.05
    assert rig.control._homing_saved == {}


def test_a_failed_soft_write_refuses_homing_and_restores(rig):
    rig.clients["y"].ignore_writes = True
    with pytest.raises(CommandError, match="soft homing gains"):
        rig.control.set_homing_stall_mode(1)
    assert rig.stall_calls == []
    assert rig.ram("x") == 0.05
    assert rig.toolhead.homed == "z"
    assert rig.events[0][0] == "homing_gains_failed"


def test_a_failed_restore_unhomes_reports_and_retries(rig):
    rig.control.set_homing_stall_mode(1)
    rig.clients["x"].ignore_writes = True
    rig.control.set_homing_stall_mode(2)
    assert rig.ram("x") == 0.032
    assert rig.toolhead.homed == "z"
    assert rig.control._param_status(0.0)["rehome_pending"] is True
    assert "still in the X/Y motors" in rig.messages[-1]
    assert rig.control._homing_saved["x"] == {"spd_kp": 0.05}
    assert rig.control._param_status(0.0)["homing_gains"]["last_error"]
    # the next session keeps the saved value, not the soft one in RAM
    rig.clients["x"].ignore_writes = False
    rig.control.set_homing_stall_mode(1)
    rig.control.set_homing_stall_mode(2)
    assert rig.ram("x") == 0.05
    assert rig.control._homing_saved == {}


def test_a_motor_fault_blocks_the_restore_and_unhomes(rig):
    rig.control.set_homing_stall_mode(1)
    rig.control.motor_fault_detail = {"y": {"active": True}}
    rig.control.set_homing_stall_mode(2)
    assert rig.ram("y") == 0.03
    assert rig.toolhead.homed == "z"
    assert "motor_fault" in rig.messages[-1]
