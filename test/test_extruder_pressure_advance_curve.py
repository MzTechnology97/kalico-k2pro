"""Pressure advance as one value or as a curve over the flow.

The toolhead and the C helper are fakes: the tests check which helper call
SET_PRESSURE_ADVANCE ends in, and the values of the curve it sends.
"""

import math
import types

import pytest

from klippy.kinematics import extruder

AREA = math.pi * (1.75 / 2) ** 2


class Gcmd:
    error = Exception

    def __init__(self, **params):
        self.params = params
        self.responses = []

    def get_float(self, name, default=None, **limits):
        return self.params.get(name, default)

    def respond_info(self, msg):
        self.responses.append(msg)


class Lib:
    def __init__(self):
        self.calls = []

    def extruder_set_pressure_advance(self, sk, print_time, advance, smooth):
        self.calls.append(("value", advance, smooth))

    def extruder_set_pressure_advance_curve(
        self, sk, print_time, smooth, n, vel_step, advance, slope
    ):
        self.calls.append(("curve", smooth, n, vel_step, advance, slope))
        return 0


@pytest.fixture
def stepper(monkeypatch):
    lib = Lib()
    ffi = types.SimpleNamespace(new=lambda ctype, values: list(values))
    monkeypatch.setattr(extruder.chelper, "get_ffi", lambda: (ffi, lib))
    monkeypatch.setattr(
        extruder,
        "get_danger_options",
        lambda: types.SimpleNamespace(
            override_pressure_advance_smooth_time_max=0.2,
            log_pressure_advance_changes=False,
        ),
    )
    toolhead = types.SimpleNamespace(
        flush_step_generation=lambda: None,
        register_lookahead_callback=lambda callback: callback(1.0),
        get_extruder=lambda: types.SimpleNamespace(filament_area=AREA),
    )
    objects = {
        "toolhead": toolhead,
        "motion_queuing": types.SimpleNamespace(
            check_step_generation_scan_windows=lambda: None
        ),
    }
    es = extruder.ExtruderStepper.__new__(extruder.ExtruderStepper)
    es.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=None: objects.get(name, default),
        command_error=Exception,
    )
    es.name = "extruder"
    es.motion_queue = None
    es.sk_extruder = object()
    es.config_pa = 0.038
    es.pressure_advance = es.pressure_advance_smooth_time = 0.0
    es.pressure_advance_flow_exponent = 0.0
    es.pressure_advance_min_flow = extruder.PA_CURVE_DEFAULT_MIN_FLOW
    es.pressure_advance_max_flow = extruder.PA_CURVE_DEFAULT_MAX_FLOW
    es._last_live_pa = None
    es._last_live_pa_time = 0.0
    es.lib = lib
    return es


def test_curve_follows_the_power_law():
    n, step, advances, slopes = extruder._build_power_law_curve(
        0.06, 0.4, 1.0, 50.0, AREA
    )
    assert n == len(advances) == len(slopes) == extruder.PA_CURVE_MIN_KNOTS
    assert advances[0] == 0.0
    velocity = (n - 1) * step
    assert velocity * AREA == pytest.approx(50.0)
    # Far above MIN_FLOW the advance is ADVANCE * flow^-FLOW_EXPONENT
    assert advances[-1] / velocity == pytest.approx(0.06 * 50.0**-0.4, rel=1e-3)
    # Below MIN_FLOW it levels off at the MIN_FLOW value
    assert slopes[0] == pytest.approx(0.06)
    assert all(b > a for a, b in zip(advances, advances[1:]))


@pytest.mark.parametrize("exponent", [0.0, 1.0])
def test_curve_rejects_exponents_outside_0_1(exponent):
    with pytest.raises(ValueError):
        extruder._build_power_law_curve(0.06, exponent, 1.0, 50.0, AREA)


def test_plain_advance_stays_a_single_value(stepper):
    stepper.cmd_SET_PRESSURE_ADVANCE(Gcmd(ADVANCE=0.045, SMOOTH_TIME=0.04))
    stepper.cmd_SET_PRESSURE_ADVANCE(Gcmd(ADVANCE=0.05))
    assert stepper.lib.calls == [("value", 0.045, 0.04), ("value", 0.05, 0.04)]
    status = stepper.get_status(0.0)
    assert status["pressure_advance"] == 0.05
    assert status["pressure_advance_flow_exponent"] == 0.0


def test_curve_ignores_slicer_advance_until_switched_off(stepper):
    stepper.cmd_SET_PRESSURE_ADVANCE(
        Gcmd(ADVANCE=0.06, FLOW_EXPONENT=0.4, SMOOTH_TIME=0.04)
    )
    assert [call[0] for call in stepper.lib.calls] == ["curve"]

    slicer = Gcmd(ADVANCE=0.03)
    stepper.cmd_SET_PRESSURE_ADVANCE(slicer)
    assert len(stepper.lib.calls) == 1
    assert "ignoring ADVANCE" in slicer.responses[0]
    assert stepper.pressure_advance == 0.06

    stepper.cmd_SET_PRESSURE_ADVANCE(Gcmd(FLOW_EXPONENT=0.0))
    assert stepper.lib.calls[-1] == ("value", stepper.config_pa, 0.04)
    assert stepper.pressure_advance_flow_exponent == 0.0
