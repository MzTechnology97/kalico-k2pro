"""START_PRINT: hot nozzle clean before probing, saved axis twist switch.

START_PRINT cleans the nozzle hot, then cools it to the probing temperature;
START_PRINT_ATC keeps the axis twist calibration on or off across restarts.
The macros are rendered with the same Jinja settings Klipper uses; the test
checks the order of the generated commands in the three probe setups:
PRTouch as the probe, Cartographer alone, and PRTouch homing with a
Cartographer mesh (mixed).
"""

import ast
import configparser
import pathlib
import re

import jinja2
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONFIGS = (
    ROOT / "config" / "k2" / "macros" / "print.cfg",
    ROOT / "config" / "k2" / "reference" / "k2pro-cm5" / "macros" / "print.cfg",
)
ENV = jinja2.Environment(
    "{%",
    "%}",
    "{",
    "}",
    extensions=["jinja2.ext.do", "jinja2.ext.loopcontrols"],
)


def load(path):
    parser = configparser.RawConfigParser(
        strict=False, inline_comment_prefixes=(";", "#")
    )
    parser.read(path, encoding="utf-8")
    variables = {
        key[len("variable_") :]: ast.literal_eval(value)
        for key, value in parser.items("gcode_macro _START_PRINT_VARS")
        if key.startswith("variable_")
    }
    return parser, variables


class MacroError(Exception):
    pass


def printer(
    variables, mode, fan_speed=0.0, saved=None, switch=None, flow_exponent=0.0
):
    config = {"heater_generic chamber_heater": {"max_delta": "10"}}
    status = {
        "toolhead": {"extruder": "extruder"},
        "extruder": {"pressure_advance_flow_exponent": flow_exponent},
        "gcode_macro _START_PRINT_VARS": variables,
        "configfile": {"config": config},
        "exclude_object": {"objects": []},
        "fan": {"speed": fan_speed},
    }
    if saved is not None:
        status["save_variables"] = {"variables": saved}
    if switch is not None:
        status["output_pin axis_twist_compensation"] = {"value": float(switch)}
    if mode in ("prtouch", "mixed"):
        status["prtouch"] = {}
        config["prtouch"] = {
            "register_as_probe": "True" if mode == "prtouch" else "False"
        }
    return status


def render(parser, macro, status, **params):
    template = ENV.from_string(parser.get("gcode_macro " + macro, "gcode"))

    def raise_error(msg):
        raise MacroError(msg)

    text = template.render(
        printer=status,
        params={k: str(v) for k, v in params.items()},
        rawparams="",
        action_raise_error=raise_error,
    )
    return [line.strip() for line in text.splitlines() if line.strip()]


def index(lines, prefix):
    found = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    assert found, "%r not in %r" % (prefix, lines)
    return found[0]


@pytest.fixture(params=CONFIGS, ids=["k2", "reference"])
def config(request):
    return load(request.param)


@pytest.mark.parametrize(
    "mode, home",
    [
        ("prtouch", "PRTOUCH_HOME"),
        ("cartographer", "CARTOGRAPHER_TOUCH_HOME"),
        ("mixed", "PRTOUCH_HOME"),
    ],
)
def test_hot_clean_runs_before_the_probing_clean(config, mode, home):
    parser, variables = config
    lines = render(
        parser,
        "START_PRINT",
        printer(variables, mode),
        EXTRUDER_TEMP=250,
        BED_TEMP=80,
        MATERIAL="PETG",
    )
    hot = index(lines, "_NOZZLE_HOT_CLEAN")
    assert lines[hot] == "_NOZZLE_HOT_CLEAN TEMP=240.0 PROBE_TEMP=140"
    assert [line for line in lines if line.startswith("_NOZZLE_HOT_CLEAN")] == [
        lines[hot]
    ]
    wait = index(lines, "TEMPERATURE_WAIT SENSOR=extruder")
    clean = index(lines, "NOZZLE_CLEAN")
    assert hot < wait < clean < index(lines, home)
    bed = index(lines, "TEMPERATURE_WAIT SENSOR=heater_bed")
    # The hot clean runs while the bed heats.
    assert index(lines, "HOME_IF_NEEDED") < hot < bed < wait
    if mode == "prtouch":
        # PRTouch probes the mesh with the nozzle: clean before the mesh.
        assert clean < index(lines, "BED_MESH_CALIBRATE")
    else:
        assert index(lines, "BED_MESH_CALIBRATE") < clean


@pytest.mark.parametrize("flow_exponent, reset", [(0.76, True), (0.0, False)])
def test_leftover_pressure_advance_curve_is_reset(config, flow_exponent, reset):
    parser, variables = config
    lines = render(
        parser,
        "START_PRINT",
        printer(variables, "mixed", flow_exponent=flow_exponent),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    command = "SET_PRESSURE_ADVANCE FLOW_EXPONENT=0"
    assert (command in lines) is reset
    if reset:
        assert lines.index(command) == 0


def test_hot_clean_can_be_disabled(config):
    parser, variables = config
    variables = dict(variables, hot_clean=0)
    lines = render(
        parser,
        "START_PRINT",
        printer(variables, "prtouch"),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    assert not any(line.startswith("_NOZZLE_HOT_CLEAN") for line in lines)
    assert any(line == "NOZZLE_CLEAN" for line in lines)


def test_no_hot_clean_close_to_the_probing_temperature(config):
    parser, variables = config
    lines = render(
        parser,
        "START_PRINT",
        printer(variables, "prtouch"),
        EXTRUDER_TEMP=165,
        MATERIAL="TPU",
    )
    assert not any(line.startswith("_NOZZLE_HOT_CLEAN") for line in lines)


def test_hot_clean_sequence_and_fan_restore(config):
    parser, variables = config
    lines = render(
        parser,
        "_NOZZLE_HOT_CLEAN",
        printer(variables, "prtouch", fan_speed=0.4),
        TEMP=240,
        PROBE_TEMP=140,
    )
    order = [
        "BOX_GO_TO_WASTEBIN",
        "M104 S240.0",
        "TEMPERATURE_WAIT SENSOR=extruder MINIMUM=238.0",
        "G1 E-2.0 F1800",
        "NOZZLE_CLEAN",
        "M104 S175.0",
        "M106 P0 S255",
        "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=177.0",
        "M104 S140.0",
        "TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=142.0",
        "M106 P0 S102",
    ]
    positions = [lines.index(line) for line in order]
    assert positions == sorted(positions), lines
    # The second clean runs at 175 C, before cooling to the probing temperature.
    cleans = [i for i, line in enumerate(lines) if line == "NOZZLE_CLEAN"]
    assert len(cleans) == 2
    assert (
        lines.index("TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=177.0")
        < cleans[1]
        < lines.index("M104 S140.0")
    )
    # The retract is relative and leaves the G-code state as it was.
    assert lines.index("M83") < lines.index("G1 E-2.0 F1800")
    assert lines.index("G1 E-2.0 F1800") < lines.index(
        "RESTORE_GCODE_STATE NAME=_NOZZLE_HOT_CLEAN"
    )


@pytest.mark.parametrize("final_clean_temp, temp", [(0, 240), (175, 180)])
def test_no_final_clean_when_disabled_or_too_close(
    config, final_clean_temp, temp
):
    parser, variables = config
    variables = dict(variables, final_clean_temp=final_clean_temp)
    lines = render(
        parser,
        "_NOZZLE_HOT_CLEAN",
        printer(variables, "prtouch"),
        TEMP=temp,
        PROBE_TEMP=140,
    )
    assert lines.count("NOZZLE_CLEAN") == 1


def test_hot_clean_without_retract(config):
    parser, variables = config
    variables = dict(variables, hot_clean_retract=0)
    lines = render(
        parser,
        "_NOZZLE_HOT_CLEAN",
        printer(variables, "prtouch"),
        TEMP=240,
        PROBE_TEMP=140,
    )
    assert not any(line.startswith("G1 E") for line in lines)
    assert lines[-1] == "M106 P0 S0"


# --- chamber settle -----------------------------------------------------------


def settle_status(variables, switch=1):
    status = printer(variables, "mixed")
    if switch is not None:
        status["output_pin heat_soak_auto"] = {"value": float(switch)}
    status["toolhead"].update(
        axis_minimum={"x": 0.0, "y": 0.0}, axis_maximum={"x": 300.0, "y": 300.0}
    )
    return status


def run_settle(
    parser, temps, target=0.0, max_minutes=30, head_start=(), heated=45 * 60
):
    """Run the START_PRINT loop on one chamber temperature per minute.

    head_start: minutes of the WAIT=0 samples taken during the hot clean.
    heated: seconds of bed heat in the frame when the print starts.
    """
    template = ENV.from_string(
        parser.get("gcode_macro _HEAT_SOAK_AUTO", "gcode")
    )
    state = {
        "samples": (),
        "done": 0,
        "heated": heated,
        "heated_at": 1000,
    }
    minutes = 0
    loop = [None] * (2 * max_minutes + 1)
    for early in [*head_start, *loop]:
        minutes = minutes if early is None else early
        chamber = {"temperature": temps[min(int(minutes), len(temps) - 1)]}
        params = {
            "TARGET": str(target),
            "MAX_DELTA": "1.0",
            "MAX": str(max_minutes),
        }
        text = template.render(
            printer={
                "heater_generic chamber_heater": chamber,
                "gcode_macro _START_PRINT_VARS": {"heat_soak_auto_cold": 45},
                "heater_bed": {"temperature": 60.0, "target": 60.0},
                "toolhead": {"estimated_print_time": 1000.0 + minutes * 60},
            },
            params=params if early is None else {"WAIT": "0"},
            **state,
        )
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("SET_GCODE_VARIABLE"):
                name, value = re.fullmatch(
                    r"\S+ MACRO=\S+ VARIABLE=(\S+) VALUE=(\S+)", line
                ).groups()
                state[name] = ast.literal_eval(value)
            minutes += 0.5 * (line == "G4 P30000")
    assert state["done"] == 1
    return minutes


# Chamber temperatures recorded on the reference printer, one per minute from
# the moment the bed is hot.
SETTLED = [30.8, 30.9, 30.8, 30.7, 30.7, 30.8, 30.9]
COLD_START = [25.6, 26.0, 26.4, 26.8, 26.9, 27.1, 27.5, 27.9, 28.1, 28.1, 28.2]
COLD_START += [28.4, 28.5, 28.7, 28.8, 29.0, 29.2, 29.4, 29.6, 29.7, 29.6, 29.5]
COOLING = [37.4, 36.6, 36.0, 35.7, 35.4, 35.2, 35.0, 34.9, 34.7, 34.6, 34.4]
COOLING += [34.3, 34.2, 34.0, 34.0, 33.8, 33.8, 33.7]
HEATED = [
    42.6,
    44.1,
    45.1,
    45.8,
    46.4,
    47.2,
    48.0,
    48.3,
    48.9,
    49.5,
    49.9,
    50.0,
]
HEATED += [50.6, 50.9, 49.3, 49.9, 50.9, 49.7, 49.2, 50.7, 50.0, 49.0]


@pytest.mark.parametrize(
    "temps, target, minutes",
    [
        (SETTLED, 0, 5),
        (COLD_START, 0, 21),
        (COOLING, 0, 16),
        (HEATED, 50, 11),  # chamber heater swinging around its target
        ([20.0 + i for i in range(40)], 0, 30),  # never steady: the limit
        ([20.0 + i for i in range(40)], 65, 30),
    ],
)
def test_settle_waits_for_a_steady_chamber(config, temps, target, minutes):
    parser, _variables = config
    assert run_settle(parser, temps, target) == minutes


@pytest.mark.parametrize(
    "heated, max_minutes, minutes",
    [
        (0, 60, 45),  # cold frame: the steady air is not enough
        (30 * 60, 60, 15),  # preheated by hand, or a print that just ended
        (45 * 60, 60, 5),  # warm frame: only the chamber counts
        (0, 30, 30),  # the limit always wins
    ],
)
def test_settle_warms_up_a_cold_frame(config, heated, max_minutes, minutes):
    parser, _variables = config
    assert (
        run_settle(parser, SETTLED, max_minutes=max_minutes, heated=heated)
        == minutes
    )


@pytest.mark.parametrize(
    "heated, heated_at, target, temperature, expected",
    [
        (600, 940, 60.0, 60.0, 660),
        (2690, 940, 60.0, 60.0, 2700),  # never more than the cold soak
        (600, 940, 0.0, 60.0, 540),  # heater off: the frame cools
        (30, 940, 0.0, 25.0, 0),
        (0, 0, 0.0, 70.0, 2700),  # Klipper restarted with a hot bed
        (0, 0, 0.0, 25.0, 0),
    ],
)
def test_clock_follows_the_bed_heater(
    config, heated, heated_at, target, temperature, expected
):
    parser, variables = config
    text = ENV.from_string(
        parser.get("delayed_gcode _HEAT_SOAK_CLOCK", "gcode")
    ).render(
        printer={
            "gcode_macro _START_PRINT_VARS": variables,
            "gcode_macro _HEAT_SOAK_AUTO": {
                "heated": heated,
                "heated_at": heated_at,
            },
            "toolhead": {"estimated_print_time": 1000.4},
            "heater_bed": {"target": target, "temperature": temperature},
        }
    )
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    prefix = "SET_GCODE_VARIABLE MACRO=_HEAT_SOAK_AUTO VARIABLE="
    assert lines == [
        prefix + "heated VALUE=%d" % expected,
        prefix + "heated_at VALUE=1000",
        "UPDATE_DELAYED_GCODE ID=_HEAT_SOAK_CLOCK DURATION=60",
    ]


def test_settle_counts_the_time_of_the_hot_clean(config):
    parser, _variables = config
    assert run_settle(parser, SETTLED, head_start=(0, 1, 2)) == 5
    # Three minutes in the hot clean, two left: not five more.
    assert run_settle(parser, [30.0], head_start=(0, 3)) == 5
    # A chamber that moved during the clean still has to settle.
    moving = [38.0, 37.0, 36.0, 35.0]
    assert run_settle(parser, moving, head_start=(0, 1, 2, 3)) == 8


def test_settle_ignores_a_cold_bed(config):
    parser, _variables = config
    text = ENV.from_string(
        parser.get("gcode_macro _HEAT_SOAK_AUTO", "gcode")
    ).render(
        printer={"heater_bed": {"temperature": 40.0, "target": 60.0}},
        params={"WAIT": "0"},
        samples=(),
        done=0,
    )
    assert not text.strip()


@pytest.mark.parametrize(
    "switch, default, params, runs",
    [
        (1, 0, {}, True),
        (0, 1, {}, False),  # the switch wins over the default
        (None, 1, {}, True),  # no virtual pin: the default applies
        (1, 0, {"SOAK_TIME": 0}, False),  # the slicer decides
    ],
)
def test_settle_runs_before_probing(config, switch, default, params, runs):
    parser, variables = config
    variables = dict(variables, heat_soak_auto=default)
    lines = render(
        parser,
        "START_PRINT",
        settle_status(variables, switch),
        BED_TEMP=100,
        CHAMBER_TEMP=60,
        MATERIAL="ABS",
        **params,
    )
    steps = [i for i, s in enumerate(lines) if s.startswith("_HEAT_SOAK_AUTO")]
    assert len(steps) == (121 if runs else 0)
    if runs:
        assert lines.index("G1 Z5 F600") < steps[0]
        assert (
            index(lines, 'TEMPERATURE_WAIT SENSOR="heater_generic chamber')
            < steps[0]
        )
        assert steps[-1] < index(lines, "BED_MESH_CALIBRATE")
        assert steps[-1] < index(lines, "PRTOUCH_HOME")


# --- axis twist calibration switch -------------------------------------------

ATC_COMMANDS = (
    "PRTOUCH_AXIS_TWIST_COMPENSATION",
    "AXIS_TWIST_COMPENSATION_LINE",
)


def atc_lines(lines):
    return [line for line in lines if line.startswith(ATC_COMMANDS)]


@pytest.mark.parametrize(
    "mode, command",
    [
        ("cartographer", "AXIS_TWIST_COMPENSATION_LINE"),
        ("mixed", "PRTOUCH_AXIS_TWIST_COMPENSATION"),
    ],
)
def test_saved_switch_turns_the_calibration_on_and_off(config, mode, command):
    parser, variables = config
    variables = dict(variables, adaptive_axis_twist_comp=0)
    on = render(
        parser,
        "START_PRINT",
        printer(variables, mode, saved={"axis_twist_compensation": 1}),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    assert atc_lines(on) and atc_lines(on)[0].startswith(command)
    # Cleaned hot, then calibrated, then meshed.
    assert (
        index(on, "_NOZZLE_HOT_CLEAN")
        < index(on, command)
        < index(on, "BED_MESH_CALIBRATE")
    )
    variables = dict(variables, adaptive_axis_twist_comp=1)
    off = render(
        parser,
        "START_PRINT",
        printer(variables, mode, saved={"axis_twist_compensation": 0}),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    assert atc_lines(off) == []


def test_default_applies_until_a_value_is_saved(config):
    parser, variables = config
    variables = dict(variables, adaptive_axis_twist_comp=1)
    for saved in ({}, None):
        lines = render(
            parser,
            "START_PRINT",
            printer(variables, "cartographer", saved=saved),
            EXTRUDER_TEMP=250,
            MATERIAL="PETG",
        )
        assert atc_lines(lines)


def test_print_parameter_overrides_the_saved_switch(config):
    parser, variables = config
    lines = render(
        parser,
        "START_PRINT",
        printer(
            variables, "cartographer", saved={"axis_twist_compensation": 1}
        ),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
        ATC=0,
    )
    assert atc_lines(lines) == []


def test_prtouch_probe_skips_the_calibration_and_says_so(config):
    parser, variables = config
    lines = render(
        parser,
        "START_PRINT",
        printer(variables, "prtouch", saved={"axis_twist_compensation": 1}),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    assert atc_lines(lines) == []
    assert any("Axis twist calibration skipped" in line for line in lines)
    assert "AXIS_TWIST_COMPENSATION_CLEAR" in lines


@pytest.mark.parametrize(
    "mode, text",
    [
        ("cartographer", "on (Cartographer touch)"),
        ("mixed", "on (PRTouch reference with the Cartographer scan)"),
        ("prtouch", "on (not used: PRTouch probes with the nozzle"),
    ],
)
def test_switch_saves_and_reports(config, mode, text):
    parser, variables = config
    lines = render(
        parser, "START_PRINT_ATC", printer(variables, mode, saved={}), ENABLE=1
    )
    assert lines[0] == "SAVE_VARIABLE VARIABLE=axis_twist_compensation VALUE=1"
    assert text in lines[-1]


def test_switch_without_enable_shows_the_saved_state(config):
    parser, variables = config
    variables = dict(variables, adaptive_axis_twist_comp=1)
    lines = render(
        parser,
        "START_PRINT_ATC",
        printer(
            variables, "cartographer", saved={"axis_twist_compensation": 0}
        ),
    )
    assert not any(line.startswith("SAVE_VARIABLE") for line in lines)
    assert "calibration at print start: off" in lines[-1]
    lines = render(
        parser, "START_PRINT_ATC", printer(variables, "cartographer", saved={})
    )
    assert "calibration at print start: on" in lines[-1]


def test_switch_rejects_other_values(config):
    parser, variables = config
    with pytest.raises(MacroError, match="ENABLE must be 0 or 1"):
        render(
            parser,
            "START_PRINT_ATC",
            printer(variables, "cartographer", saved={}),
            ENABLE=2,
        )


def test_save_variables_file_is_declared(config):
    parser, _variables = config
    assert (
        parser.get("save_variables", "filename")
        == "~/printer_data/config/macros/k2_start_print_variables.cfg"
    )


# --- Mainsail switch (virtual pin) -------------------------------------------


@pytest.fixture(params=[c.parent for c in CONFIGS], ids=["k2", "reference"])
def switch_config(request):
    parser = configparser.RawConfigParser(
        strict=False, inline_comment_prefixes=(";", "#")
    )
    parser.read(request.param / "openhost_controls.cfg", encoding="utf-8")
    start, variables = load(request.param / "print.cfg")
    return parser, start, variables


def test_switch_is_a_virtual_output_pin(switch_config):
    parser, _start, _variables = switch_config
    assert parser.has_section("virtual_pins")
    assert (
        parser.get("output_pin axis_twist_compensation", "pin")
        == "virtual_pin:axis_twist_compensation"
    )


@pytest.mark.parametrize("mode", ["cartographer", "mixed"])
def test_start_print_follows_the_switch(switch_config, mode):
    _parser, start, variables = switch_config
    # The switch wins over the saved value and the default.
    variables = dict(variables, adaptive_axis_twist_comp=0)
    on = render(
        start,
        "START_PRINT",
        printer(
            variables, mode, saved={"axis_twist_compensation": 0}, switch=1
        ),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    assert atc_lines(on)
    variables = dict(variables, adaptive_axis_twist_comp=1)
    off = render(
        start,
        "START_PRINT",
        printer(
            variables, mode, saved={"axis_twist_compensation": 1}, switch=0
        ),
        EXTRUDER_TEMP=250,
        MATERIAL="PETG",
    )
    assert atc_lines(off) == []


def test_console_command_moves_the_switch(switch_config):
    _parser, start, variables = switch_config
    lines = render(
        start,
        "START_PRINT_ATC",
        printer(variables, "cartographer", saved={}, switch=0),
        ENABLE=1,
    )
    assert lines[0] == "SET_PIN PIN=axis_twist_compensation VALUE=1"
    assert not any(line.startswith("SAVE_VARIABLE") for line in lines)
    lines = render(
        start,
        "START_PRINT_ATC",
        printer(
            variables,
            "cartographer",
            saved={"axis_twist_compensation": 0},
            switch=1,
        ),
    )
    assert "calibration at print start: on" in lines[-1]


@pytest.mark.parametrize(
    "pin", ["axis_twist_compensation", "heat_soak_auto", "hybrid_mesh"]
)
@pytest.mark.parametrize("value, saved", [("1.00", 1), ("0", 0), ("0.0", 0)])
def test_set_pin_saves_the_switch(switch_config, pin, value, saved):
    parser, _start, variables = switch_config
    lines = render(
        parser,
        "SET_PIN",
        printer(variables, "cartographer"),
        PIN=pin,
        VALUE=value,
    )
    assert lines == [
        "_SET_PIN_OPENHOST",
        "SAVE_VARIABLE VARIABLE=%s VALUE=%d" % (pin, saved),
    ]


def test_set_pin_passes_other_pins_through(switch_config):
    parser, _start, variables = switch_config
    template = ENV.from_string(parser.get("gcode_macro SET_PIN", "gcode"))
    text = template.render(
        printer=printer(variables, "cartographer"),
        params={"PIN": "LED", "VALUE": "1"},
        rawparams="PIN=LED VALUE=1",
    )
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    assert lines == ["_SET_PIN_OPENHOST PIN=LED VALUE=1"]
    assert (
        parser.get("gcode_macro SET_PIN", "rename_existing")
        == "_SET_PIN_OPENHOST"
    )


@pytest.mark.parametrize(
    "saved, default, expected",
    [
        ({"axis_twist_compensation": 1}, 0, 1),
        ({"axis_twist_compensation": 0}, 1, 0),
        ({}, 1, 1),
    ],
)
def test_switch_restored_after_start(switch_config, saved, default, expected):
    parser, _start, variables = switch_config
    variables = dict(variables, adaptive_axis_twist_comp=default)
    template = ENV.from_string(
        parser.get("delayed_gcode _AXIS_TWIST_SWITCH_RESTORE", "gcode")
    )
    text = template.render(
        printer=printer(variables, "cartographer", saved=saved), params={}
    )
    assert (
        text.strip()
        == "_SET_PIN_OPENHOST PIN=axis_twist_compensation VALUE=%d" % expected
    )
    assert (
        parser.get(
            "delayed_gcode _AXIS_TWIST_SWITCH_RESTORE", "initial_duration"
        )
        == "1"
    )


def test_heat_soak_auto_switch(switch_config):
    parser, _start, variables = switch_config
    assert (
        parser.get("output_pin heat_soak_auto", "pin")
        == "virtual_pin:heat_soak_auto"
    )
    template = ENV.from_string(
        parser.get("delayed_gcode _HEAT_SOAK_AUTO_SWITCH_RESTORE", "gcode")
    )
    for saved, default, expected in (({"heat_soak_auto": 1}, 0, 1), ({}, 1, 1)):
        status = printer(
            dict(variables, heat_soak_auto=default), "mixed", saved=saved
        )
        assert (
            template.render(printer=status, params={}).strip()
            == "_SET_PIN_OPENHOST PIN=heat_soak_auto VALUE=%d" % expected
        )


@pytest.mark.parametrize("on", [0, 1])
@pytest.mark.parametrize("mode", ["prtouch", "cartographer", "mixed"])
def test_hybrid_mesh_replaces_the_twist_line(switch_config, mode, on):
    parser, start, variables = switch_config
    assert (
        parser.get("output_pin hybrid_mesh", "pin") == "virtual_pin:hybrid_mesh"
    )
    status = printer(variables, mode, saved={"hybrid_mesh": 1 - on}, switch=1)
    if mode != "prtouch":
        status["cartographer"] = {}
    status["output_pin hybrid_mesh"] = {"value": float(on)}
    lines = render(
        start, "START_PRINT", status, EXTRUDER_TEMP=250, MATERIAL="PETG"
    )
    hybrid = on and mode == "mixed"
    assert bool(atc_lines(lines)) == (mode != "prtouch" and not hybrid)
    assert (
        "BED_MESH_TOUCH_CORRECT SAMPLES=1 HORIZONTAL_MOVE_Z=2" in lines
    ) == bool(hybrid)
    if hybrid:
        # Scan without a twist map, clean, touch, then set Z for the print.
        assert (
            index(lines, "AXIS_TWIST_COMPENSATION_CLEAR")
            < index(lines, "BED_MESH_CALIBRATE")
            < index(lines, "BED_MESH_TOUCH_CORRECT")
            < index(lines, "PRTOUCH_HOME")
        )
        assert index(lines, "NOZZLE_CLEAN") < index(
            lines, "BED_MESH_TOUCH_CORRECT"
        )


@pytest.mark.parametrize("saved, value", [({"hybrid_mesh": 1}, 1), ({}, 0)])
def test_hybrid_mesh_switch_is_restored(switch_config, saved, value):
    parser, _start, variables = switch_config
    lines = ENV.from_string(
        parser.get("delayed_gcode _HYBRID_MESH_SWITCH_RESTORE", "gcode")
    ).render(printer=printer(variables, "mixed", saved=saved), params={})
    assert lines.strip() == "_SET_PIN_OPENHOST PIN=hybrid_mesh VALUE=%d" % value


# --- wrapped command names ----------------------------------------------------


def test_wrapped_names_have_no_digits(switch_config):
    # Klipper's G-code parser splits a command name at its first digit.
    parser, _start, _variables = switch_config
    for section in parser.sections():
        if parser.has_option(section, "rename_existing"):
            name = parser.get(section, "rename_existing")
            assert not any(ch.isdigit() for ch in name), name
