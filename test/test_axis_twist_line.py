"""Line calibration on top of Kalico's mesh-based axis twist compensation."""

import configparser

import pytest
import test_axis_twist_compensation as base

from klippy.configfile import ConfigWrapper
from klippy.extras import axis_twist_compensation as twist
from klippy.extras import probe
from klippy.gcode import CommandError

LINE = {
    "calibrate_start_x": "20",
    "calibrate_end_x": "100",
    "calibrate_y": "50",
}


def manager(printer, options=LINE, sections=None):
    parser = configparser.RawConfigParser()
    parser.read_dict(
        {"axis_twist_compensation": dict(options), **(sections or {})}
    )
    return printer.load_object(
        ConfigWrapper(printer, parser, {}, "axis_twist_compensation"),
        "axis_twist_compensation",
    )


def run(printer, name="AXIS_TWIST_COMPENSATION_LINE", **params):
    gcode = printer.objects["gcode"]
    gcode.commands[name](gcode.create_gcode_command(name, name, params))


def test_line_becomes_a_map_constant_across_the_other_axis():
    printer, target, reference = base._make_probe_setup()
    twists = manager(printer)
    run(printer, PROBE="target", REFERENCE_PROBE="reference", SAMPLES="3")
    points = [(20.0, 50.0), (40.0, 50.0), (60.0, 50.0), (80.0, 50.0)]
    points.append((100.0, 50.0))
    assert target.measured == reference.measured == points
    assert printer.sessions == [
        ("target", "begin"),
        ("target", "end"),
        ("reference", "begin"),
        ("reference", "end"),
    ]
    mesh = twists.maps["target"].mesh
    # target reads 0.0001 * x * y + 2 too high: the map removes the part
    # that changes along the line and leaves the mean to the Z offset
    for x in (20.0, 50.0, 100.0):
        for y in (-40.0, 50.0, 240.0):
            assert mesh.calc_z(x, y) == pytest.approx(-0.005 * (x - 60.0))
    assert mesh.calc_z(0.0, 50.0) == pytest.approx(0.2)  # clamped
    assert mesh.calc_z(150.0, 50.0) == pytest.approx(-0.2)
    # applied to the target probe only, at its own XY offset
    position = [33.0, 53.0, 0.0]
    assert twists.get_z_compensation_value(position, target) == pytest.approx(
        0.1
    )
    assert twists.get_z_compensation_value(position, reference) == 0.0
    saved = printer.saved["axis_twist_compensation target"]
    assert saved["reference_probe"] == "reference"
    assert saved["x_count"] == "5" and saved["y_count"] == "2"
    assert saved["algo"] == "direct"


def test_saved_line_map_loads_again():
    printer, target, reference = base._make_probe_setup()
    twists = manager(printer)
    run(
        printer,
        PROBE="target",
        REFERENCE_PROBE="reference",
        START="30",
        END="90",
        SAMPLE_COUNT="3",
    )
    expected = twists.maps["target"].mesh.calc_z(45.0, 0.0)
    saved = {"axis_twist_compensation target": printer.saved.popitem()[1]}

    printer, target, reference = base._make_probe_setup()
    twists = manager(printer, sections=saved)
    parser = configparser.RawConfigParser()
    parser.read_dict(saved)
    twist.load_config_prefix(
        ConfigWrapper(printer, parser, {}, "axis_twist_compensation target")
    )
    assert twists.maps["target"].mesh.calc_z(45.0, 0.0) == pytest.approx(
        expected
    )


def test_y_line_and_parameters():
    printer, target, reference = base._make_probe_setup()
    twists = manager(printer, {})
    run(
        printer,
        PROBE="target",
        REFERENCE_PROBE="reference",
        AXIS="Y",
        START="10",
        END="90",
        LINE="40",
        SAMPLE_COUNT="3",
    )
    assert target.measured == [(40.0, 10.0), (40.0, 50.0), (40.0, 90.0)]
    mesh = twists.maps["target"].mesh
    for x in (0.0, 40.0, 150.0):
        assert mesh.calc_z(x, 10.0) == pytest.approx(0.16)
        assert mesh.calc_z(x, 90.0) == pytest.approx(-0.16)


def test_failed_pass_restores_the_previous_map():
    printer, target, reference = base._make_probe_setup()
    twists = manager(printer)
    run(printer, PROBE="target", REFERENCE_PROBE="reference")
    old = twists.maps["target"].mesh
    printer.saved.clear()
    for failing in (target, reference):
        failing.fail = True
        with pytest.raises(CommandError, match="Probe failed"):
            run(printer, PROBE="target", REFERENCE_PROBE="reference")
        failing.fail = False
        assert twists.maps["target"].mesh is old
        assert printer.saved == {}
        assert not target.in_session and not reference.in_session


@pytest.mark.parametrize(
    "options, params, message",
    [
        ({}, {}, "START is required"),
        (LINE, {"AXIS": "Z"}, "AXIS must be X or Y"),
        (LINE, {"START": "100", "END": "20"}, "END must be above START"),
        (LINE, {"REFERENCE_PROBE": "target"}, "cannot reference itself"),
        (LINE, {"REFERENCE_PROBE": "manual"}, "needs a reference probe"),
    ],
)
def test_rejected_commands(options, params, message):
    printer, target, reference = base._make_probe_setup()
    manager(printer, options)
    params = {"PROBE": "target", "REFERENCE_PROBE": "reference", **params}
    with pytest.raises(CommandError, match=message):
        run(printer, **params)
    assert target.measured == []


def test_configured_reference_probe_is_the_default():
    printer, target, reference = base._make_probe_setup()
    manager(printer, {**LINE, "reference_probe": "reference"})
    run(printer, PROBE="target")
    assert len(reference.measured) == 5


def test_clear_drops_one_or_all_maps():
    printer, target, reference = base._make_probe_setup()
    twists = manager(printer)
    run(printer, PROBE="target", REFERENCE_PROBE="reference")
    run(printer, PROBE="reference", REFERENCE_PROBE="target")
    run(printer, "AXIS_TWIST_COMPENSATION_CLEAR", PROBE="reference")
    assert twists.maps["reference"].mesh is None
    assert twists.maps["target"].mesh is not None
    run(printer, "AXIS_TWIST_COMPENSATION_CLEAR")
    assert twists.maps["target"].mesh is None


LEGACY = {
    "z_compensations": "-0.03, 0.0, 0.03",
    "compensation_start_x": "20",
    "compensation_end_x": "100",
}


def nozzle_setup():
    printer = base.Printer()
    probes = probe.ProbeList.get_list(printer)
    nozzle = base.Probe(printer, "nozzle", (0.0, 0.0, 0.0))
    scan = base.Probe(printer, "scan", (0.0, 18.5, 2.0))
    probes.probes.update(nozzle=nozzle, scan=scan)
    probes.default_probe = ("nozzle", nozzle)
    return printer, nozzle, scan


def test_legacy_lines_move_from_a_nozzle_default_probe_to_the_offset_probe():
    printer, nozzle, scan = nozzle_setup()
    twists = manager(printer, LEGACY)
    printer.send_event("klippy:connect")
    assert twists.get_z_compensation_value([60.0, 50.0, 0.0], nozzle) == 0.0
    for x, value in ((20.0, -0.03), (60.0, 0.0), (100.0, 0.03)):
        assert twists.get_z_compensation_value(
            [x, 50.0, 0.0], scan
        ) == pytest.approx(value)


def test_legacy_lines_stay_on_an_offset_default_probe():
    printer, target, reference = base._make_probe_setup()
    twists = manager(printer, LEGACY)
    printer.send_event("klippy:connect")
    assert twists.maps["target"].mesh is not None
    assert "reference" not in twists.maps


def test_map_calibrated_for_the_nozzle_probe_is_kept():
    printer, nozzle, scan = nozzle_setup()
    run_printer, target, reference = base._make_probe_setup()
    manager(run_printer)
    run(run_printer, PROBE="target", REFERENCE_PROBE="reference")
    saved = {"axis_twist_compensation nozzle": run_printer.saved.popitem()[1]}
    twists = manager(printer, LEGACY, saved)
    parser = configparser.RawConfigParser()
    parser.read_dict(saved)
    twist.load_config_prefix(
        ConfigWrapper(printer, parser, {}, "axis_twist_compensation nozzle")
    )
    printer.send_event("klippy:connect")
    assert twists.maps["nozzle"].mesh is not None
    assert "scan" not in twists.maps
