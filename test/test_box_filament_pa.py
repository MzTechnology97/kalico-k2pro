"""Pressure advance and maximum flow per filament profile (K2-OpenHost)."""

import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "klippy"))

from extras import box_gcode  # noqa: E402
from extras.box import DEFAULT_MAX_FLOW, Box, BoxError, BoxStore  # noqa: E402
from extras.box_k2rfid_catalog import K2RfidMaterialCatalog  # noqa: E402


class FakeGcmd:
    def __init__(self, params):
        self.params = dict(params)

    def get(self, name, default=None):
        return self.params.get(name, default)

    def get_int(self, name, default=None, minval=None, maxval=None):
        value = self.params.get(name, default)
        return None if value is None else int(value)

    def get_float(self, name, default=None, minval=None, maxval=None):
        value = self.params.get(name, default)
        return None if value is None else float(value)

    def get_command_parameters(self):
        return dict(self.params)

    def error(self, message):
        return BoxError(message)


class FakeStepper:
    def __init__(self, pressure_advance=0.038, smooth_time=0.038):
        self.pressure_advance = pressure_advance
        self.pressure_advance_smooth_time = smooth_time
        self.pressure_advance_flow_exponent = 0.0
        self.pressure_advance_min_flow = 1.0
        self.pressure_advance_max_flow = 50.0
        self.calls = []

    def _set_pressure_advance(self, pressure_advance, smooth_time,
                              flow_exponent=0.0, min_flow=None, max_flow=None):
        if flow_exponent:
            self.calls.append((pressure_advance, smooth_time, flow_exponent,
                               min_flow, max_flow))
            self.pressure_advance_min_flow = min_flow
            self.pressure_advance_max_flow = max_flow
        else:
            self.calls.append((pressure_advance, smooth_time))
        self.pressure_advance = pressure_advance
        self.pressure_advance_smooth_time = smooth_time
        self.pressure_advance_flow_exponent = flow_exponent


class FakeChangeEngine:
    default_temp = 220

    def __init__(self):
        self.metadata = None

    def metadata_filament(self, slot):
        return self.metadata


PETG_CF = {"material": "PETG-CF", "brand": "IEMAI", "name": "IEMAI PETG-CF",
           "target_temp": 250}


def make_box(tmp_path, stepper=None):
    box = Box.__new__(Box)
    box.store = BoxStore(
        str(tmp_path / "filament_box.json"),
        str(tmp_path / "config" / "cfs_filaments.json"))
    box.drivers = {1: object()}
    box.change_engine = FakeChangeEngine()
    box.apply_pressure_advance = True
    box.default_pressure_advance = 0.038
    box.messages = []
    box._info = lambda responder, msg: box.messages.append(msg)
    box._param = lambda gcmd, name: gcmd.params.get(name)
    box._normal_color = lambda value: value
    box._apply_new_filament = lambda filament: None
    box.gcode = FakeGcode()
    box.pa_prompt_declined = set()
    box.pa_print_notes = set()
    box.stepper = stepper or FakeStepper()
    box.heater = FakeHeater()
    toolhead = types.SimpleNamespace(
        get_extruder=lambda: types.SimpleNamespace(
            extruder_stepper=box.stepper, get_heater=lambda: box.heater))
    box.objects = {"toolhead": toolhead}
    box.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=None: box.objects.get(
            name, default))
    return box


class FakeGcode:
    def __init__(self):
        self.raw = []
        self.scripts = []
        self.on_script = None

    def respond_raw(self, msg):
        self.raw.append(msg)

    def run_script_from_command(self, script):
        self.scripts.append(script)
        if self.on_script:
            self.on_script(script)


class FakeHeater:
    target = 0.0

    def get_status(self, eventtime):
        return {"target": self.target}


def assign(box, slot, filament_id, **profile):
    entry = box.store.filament(filament_id)
    base = {
        "material": entry["material"], "color": "#000000",
        "brand": entry["brand"], "name": entry["name"],
        "target_temp": entry["target_temp"],
        "pressure_advance": entry.get("pressure_advance"),
        "max_flow": entry.get("max_flow"),
        "spoolman_id": None, "filament_id": filament_id,
        "source": "library", "rfid_code": ""}
    base.update(profile)
    box.set_profile(slot, base)


# --- library fields ------------------------------------------------------------


def test_max_flow_is_saved_in_the_library_and_validated(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, max_flow=15))
    reloaded = BoxStore(box.store.path, box.store.library_path)
    assert reloaded.filament("90002")["max_flow"] == 15.0
    with pytest.raises(BoxError, match="max_flow"):
        box.store.set_filament("90003", dict(PETG_CF, max_flow=-1))


def test_filament_set_max_flow_and_pressure_advance_empty_clears(tmp_path):
    box = make_box(tmp_path)
    box.cmd_filament_set(FakeGcmd({
        "ID": "90002", "MATERIAL": "PETG-CF", "BRAND": "IEMAI",
        "NAME": "IEMAI PETG-CF", "TARGET_TEMP": 250,
        "MAX_FLOW": "15", "PRESSURE_ADVANCE": "0.04"}))
    saved = box.store.filament("90002")
    assert saved["max_flow"] == 15.0 and saved["pressure_advance"] == 0.04
    # absent keeps, empty clears
    box.cmd_filament_set(FakeGcmd({"ID": "90002", "MATERIAL": "PETG-CF",
                                   "PRESSURE_ADVANCE": ""}))
    saved = box.store.filament("90002")
    assert saved["pressure_advance"] is None and saved["max_flow"] == 15.0
    with pytest.raises(BoxError, match="MAX_FLOW"):
        box.cmd_filament_set(FakeGcmd({"ID": "90002", "MATERIAL": "PETG-CF",
                                       "MAX_FLOW": "500"}))


def test_material_set_updates_pa_and_max_flow_and_keeps_the_temperature(tmp_path):
    box = make_box(tmp_path)
    box.cmd_material_set(FakeGcmd({"MATERIAL": "PLA", "PRESSURE_ADVANCE": "0.032",
                                   "MAX_FLOW": "20"}))
    pla = box.store.materials["PLA"]
    assert pla == {"target_temp": 220, "pressure_advance": 0.032, "max_flow": 20.0}
    box.cmd_material_set(FakeGcmd({"MATERIAL": "PLA", "MAX_FLOW": ""}))
    assert "max_flow" not in box.store.materials["PLA"]
    assert box.store.materials["PLA"]["pressure_advance"] == 0.032
    with pytest.raises(BoxError, match="TARGET_TEMP"):
        box.cmd_material_set(FakeGcmd({"MATERIAL": "PP", "MAX_FLOW": "10"}))
    reloaded = BoxStore(box.store.path, box.store.library_path)
    assert reloaded.materials["PLA"]["pressure_advance"] == 0.032


def test_catalog_reads_max_flow_in_both_formats(tmp_path):
    path = tmp_path / "db.json"
    path.write_text(
        '{"materials": ['
        '{"id": "01001", "brand": "Creality", "name": "Hyper PLA", '
        '"material": "PLA", "target_temp": 220, "max_flow": 21},'
        '{"base": {"id": "02002", "brand": "B", "name": "B PETG", '
        '"meterialType": "PETG", "minTemp": 230, "maxTemp": 260}, '
        '"kvParam": {"filament_max_volumetric_speed": "14"}}]}')
    catalog = K2RfidMaterialCatalog(str(path))
    catalog.reload()
    flows = {e["id"]: e.get("max_flow") for e in catalog.entries}
    assert flows == {"01001": 21.0, "02002": 14.0}


# --- resolution ------------------------------------------------------------------


def test_settings_come_from_slot_then_filament_then_material_then_orca(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, max_flow=15,
                                         pressure_advance=0.04))
    assign(box, 0, "90002")
    s = box.slot_filament_settings(0)
    assert (s["pressure_advance"], s["max_flow"]) == (0.04, 15.0)
    assert s["pressure_advance_source"] == "slot"

    # a filament without values falls back to the material, then to Orca
    box.store.set_filament("90004", dict(PETG_CF, id="90004"))
    assign(box, 1, "90004")
    s = box.slot_filament_settings(1)
    assert s["pressure_advance"] is None
    assert s["max_flow"] == DEFAULT_MAX_FLOW["PETG-CF"] == 10.0
    assert s["max_flow_source"] == "OrcaSlicer generic PETG-CF"
    box.store.set_material("PETG-CF", 250, pressure_advance=0.05, max_flow=12)
    s = box.slot_filament_settings(1)
    assert (s["pressure_advance"], s["max_flow"]) == (0.05, 12.0)
    assert s["max_flow_source"] == "material PETG-CF"


# --- applying pressure advance ------------------------------------------------


def test_profile_pa_is_applied_on_load_and_printer_cfg_restored(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.04))
    box.store.set_filament("90004", dict(PETG_CF, id="90004"))
    assign(box, 0, "90002")
    assign(box, 1, "90004")

    box.activate_spool(0)
    assert box.stepper.calls == [(0.04, 0.038)]  # smooth_time kept
    assert "Pressure advance 0.0400" in box.messages[-1]
    box.activate_spool(0)
    assert len(box.stepper.calls) == 1  # unchanged: no call, no message

    box.activate_spool(1)  # no PA anywhere: back to printer.cfg
    assert box.stepper.calls[-1] == (0.038, 0.038)
    assert "printer.cfg" in box.messages[-1]


def test_file_that_sets_pa_for_the_filament_wins(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.04))
    assign(box, 0, "90002")
    box.change_engine.metadata = {"tool": 0, "pressure_advance_enabled": True,
                                  "pressure_advance": 0.049, "max_flow": None}
    box.activate_spool(0)
    assert box.stepper.calls == []
    # the library value is not replaced by the file's
    assert box.store.filament("90002")["pressure_advance"] == 0.04
    box.change_engine.metadata["pressure_advance_enabled"] = False
    box.activate_spool(0)
    assert box.stepper.calls == [(0.04, 0.038)]


def test_disabled_option_leaves_pa_alone(tmp_path):
    box = make_box(tmp_path)
    box.apply_pressure_advance = False
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.04))
    assign(box, 0, "90002")
    box.activate_spool(0)
    assert box.stepper.calls == []


# --- learning max flow, saving a calibration --------------------------------


def test_max_flow_is_learned_from_the_file_only_when_missing(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF))
    assign(box, 0, "90002")
    box.change_engine.metadata = {"tool": 0, "pressure_advance_enabled": False,
                                  "pressure_advance": None, "max_flow": 15.0}
    box.activate_spool(0)
    assert box.store.filament("90002")["max_flow"] == 15.0
    assert box.profile(0)["max_flow"] == 15.0  # the slot follows its filament
    assert any("Max flow 15" in m for m in box.messages)

    box.change_engine.metadata["max_flow"] = 9.0
    box.activate_spool(0)
    assert box.store.filament("90002")["max_flow"] == 15.0  # own value kept


def test_calibrated_pa_is_saved_in_the_custom_filament(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.05))
    assign(box, 0, "90002")
    where = box.save_slot_pressure_advance(0, 0.0412)
    assert where == "filament 90002"
    assert box.store.filament("90002")["pressure_advance"] == 0.0412
    assert box.profile(0)["pressure_advance"] == 0.0412
    assert box.stepper.calls[-1] == (0.0412, 0.038)


def test_calibrated_pa_for_a_read_only_or_manual_profile_stays_on_the_slot(tmp_path):
    box = make_box(tmp_path)
    box.store.set_system([{"id": "01001", "material": "PLA", "brand": "Creality",
                           "name": "Hyper PLA", "target_temp": 220,
                           "pressure_advance": 0.04, "system": True}])
    assign(box, 0, "01001", source="rfid")
    assert box.save_slot_pressure_advance(0, 0.031).endswith("profile")
    assert box.store.filament("01001")["pressure_advance"] == 0.04
    assert box.slot_filament_settings(0)["pressure_advance"] == 0.031

    box.set_profile(2, {"material": "PLA", "color": "#FFFFFF",
                        "source": "manual"})
    box.save_slot_pressure_advance(2, 0.033)
    assert box.profile(2)["pressure_advance"] == 0.033
    with pytest.raises(BoxError):
        box.save_slot_pressure_advance(2, 5.0)


# --- slicer metadata -------------------------------------------------------------


def test_read_metadata_finds_pa_and_max_flow_per_filament(tmp_path):
    path = tmp_path / "print.gcode"
    path.write_text(
        "G1 X1\n"
        "; adaptive_pressure_advance = 0\n"
        "; enable_pressure_advance = 1,0\n"
        "; filament_max_volumetric_speed = 15,33\n"
        "; pressure_advance = 0.049,0.04\n")
    meta = box_gcode.read_metadata(str(path))
    assert meta["pa_enabled"] == [True, False]
    assert meta["pressure_advance"] == [0.049, 0.04]
    assert meta["max_flow"] == [15.0, 33.0]


def test_change_engine_reads_the_print_metadata_once_per_print(tmp_path):
    from extras.box_change import BoxChangeEngine

    path = tmp_path / "print.gcode"
    path.write_text(
        "; enable_pressure_advance = 0,1\n"
        "; filament_max_volumetric_speed = 33,15\n"
        "; pressure_advance = 0.03,0.049\n")
    stats = types.SimpleNamespace(print_start_time=10.0, state="printing")
    sd = types.SimpleNamespace(
        get_status=lambda eventtime: {"file_path": str(path)},
        is_active=lambda: True)
    reactor = types.SimpleNamespace(monotonic=lambda: 0.0)
    objects = {"print_stats": stats, "virtual_sdcard": sd}
    engine = BoxChangeEngine.__new__(BoxChangeEngine)
    engine.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=None: objects.get(name, default),
        get_reactor=lambda: reactor)
    engine.parsed_epoch = None
    engine.pending = None
    engine.mapping_filename = "print.gcode"
    engine.active_tool, engine.active_slot = 1, 3

    meta = engine.metadata_filament(3)
    assert meta == {"tool": 1, "pressure_advance_enabled": True,
                    "pressure_advance": 0.049, "max_flow": 15.0}
    path.write_text("; enable_pressure_advance = 0,0\n")
    assert engine.metadata_filament(3)["pressure_advance_enabled"]  # cached
    stats.print_start_time = 20.0  # a new print reads the file again
    assert not engine.metadata_filament(3)["pressure_advance_enabled"]
    stats.state = "complete"
    sd.is_active = lambda: False
    assert engine.metadata_filament(3) is None


def test_slot_pa_set_saves_in_the_profile(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.02))
    assign(box, 0, "90002")
    box.cmd_slot_pa_set(FakeGcmd({"SLOT": 0, "PRESSURE_ADVANCE": 0.04}))
    assert box.store.filament("90002")["pressure_advance"] == 0.04
    assert "saved in filament 90002" in box.messages[-1]
    with pytest.raises(BoxError, match="PRESSURE_ADVANCE"):
        box.cmd_slot_pa_set(FakeGcmd({"SLOT": 0}))
    with pytest.raises(BoxError, match="no filament profile"):
        box.cmd_slot_pa_set(FakeGcmd({"SLOT": 3, "PRESSURE_ADVANCE": 0.04}))


# --- adaptive pressure advance per filament (experimental) ---------------------

CURVE = {"advance": 0.36, "flow_exponent": 0.76, "min_flow": 10.0}


def test_adaptive_fields_are_saved_validated_and_absent_by_default(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, adaptive_pa=True,
                                         pa_curve=CURVE))
    box.store.set_filament("90004", dict(PETG_CF, id="90004"))
    reloaded = BoxStore(box.store.path, box.store.library_path)
    saved = reloaded.filament("90002")
    assert saved["adaptive_pa"] is True and saved["pa_curve"] == CURVE
    # a filament that does not use it is written as before
    plain = reloaded.filament("90004")
    assert "adaptive_pa" not in plain and "pa_curve" not in plain
    text = pathlib.Path(box.store.library_path).read_text()
    assert text.count("pa_curve") == 1 and text.count("adaptive_pa") == 1
    for bad in ({"advance": 0.3, "flow_exponent": 1.0, "min_flow": 10},
                {"advance": 0.3, "flow_exponent": 0.7},
                {"advance": 0.3, "flow_exponent": 0.7, "min_flow": 10,
                 "max_flow": 15}):
        with pytest.raises(BoxError, match="pa_curve"):
            box.store.set_filament("90005", dict(PETG_CF, pa_curve=bad))
    assert BoxStore._clean_pa_curve(dict(CURVE, max_flow="25"))["max_flow"] == 25.0


def test_filament_set_adaptive_pa_and_pa_curve(tmp_path):
    box = make_box(tmp_path)
    base = {"ID": "90002", "MATERIAL": "PETG-CF"}
    box.cmd_filament_set(FakeGcmd(dict(base, ADAPTIVE_PA=1,
                                       PA_CURVE="0.36, 0.76, 10")))
    saved = box.store.filament("90002")
    assert saved["adaptive_pa"] and saved["pa_curve"] == CURVE
    box.cmd_filament_set(FakeGcmd(dict(base, NAME="x")))  # absent keeps
    assert box.store.filament("90002")["pa_curve"] == CURVE
    box.cmd_filament_set(FakeGcmd(dict(base, PA_CURVE="")))  # empty clears
    assert "pa_curve" not in box.store.filament("90002")
    with pytest.raises(BoxError, match="PA_CURVE"):
        box.cmd_filament_set(FakeGcmd(dict(base, PA_CURVE="0.36,0.76")))
    box.cmd_filament_set(FakeGcmd(dict(base, ADAPTIVE_PA=0)))
    assert "adaptive_pa" not in box.store.filament("90002")


def test_curve_is_applied_on_load_only_when_enabled(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.048,
                                         pa_curve=CURVE))
    box.store.set_filament("90004", dict(PETG_CF, id="90004",
                                         pressure_advance=0.04))
    assign(box, 0, "90002")
    assign(box, 1, "90004")

    box.activate_spool(0)  # default off: the stored curve is not used
    assert box.stepper.calls == [(0.048, 0.038)]

    box.store.set_filament("90002", dict(box.store.filament("90002"),
                                         adaptive_pa=True))
    # the file's own PA does not stop a curve the profile asks for
    box.change_engine.metadata = {"pressure_advance_enabled": True}
    box.activate_spool(0)
    assert box.stepper.calls[-1] == (0.36, 0.038, 0.76, 10.0, 50.0)
    assert "Adaptive pressure advance" in box.messages[-1]
    box.activate_spool(0)
    assert len(box.stepper.calls) == 2  # unchanged: no call

    box.change_engine.metadata = None
    box.activate_spool(1)  # a filament without it goes back to one value
    assert box.stepper.calls[-1] == (0.04, 0.038)
    assert box.stepper.pressure_advance_flow_exponent == 0.0


def test_single_value_replaces_a_curve_even_when_equal(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90004", dict(PETG_CF, id="90004",
                                         pressure_advance=0.36))
    assign(box, 1, "90004")
    box.stepper._set_pressure_advance(0.36, 0.038, 0.76, 10.0, 50.0)
    box.activate_spool(1)
    assert box.stepper.calls[-1] == (0.36, 0.038)


def test_refused_curve_falls_back_to_the_single_value(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.048,
                                         adaptive_pa=True, pa_curve=CURVE))
    assign(box, 0, "90002")
    original = box.stepper._set_pressure_advance

    def refuse(pa, smooth, flow_exponent=0.0, **kwargs):
        if flow_exponent:
            raise RuntimeError("MIN_FLOW is too small")
        original(pa, smooth)
    box.stepper._set_pressure_advance = refuse
    box.activate_spool(0)
    assert box.stepper.calls == [(0.048, 0.038)]
    assert any("refused" in m for m in box.messages)


def test_missing_curve_prompts_when_idle_and_only_notes_in_a_print(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, pressure_advance=0.048,
                                         adaptive_pa=True))
    assign(box, 0, "90002")
    stats = types.SimpleNamespace(state="printing")
    box.objects["print_stats"] = stats
    box.objects["pa_tester"] = object()

    box.activate_spool(0)
    assert box.gcode.raw == []  # no prompt in a print
    notes = [m for m in box.messages if "this print uses a single value" in m]
    assert len(notes) == 1
    assert box.stepper.calls == [(0.048, 0.038)]
    box.activate_spool(0)  # the next change in the same print: told once
    assert [m for m in box.messages
            if "this print uses a single value" in m] == notes

    stats.state = "standby"
    box.activate_spool(0)
    assert box.gcode.raw[0].startswith("// action:prompt_begin")
    assert "// action:prompt_footer_button Calibrate|_BOX_PA_CALIBRATE SLOT=0|primary" in box.gcode.raw
    assert box.gcode.raw[-1] == "// action:prompt_show"

    box.gcode.raw = []
    box.cmd_pa_calibrate(FakeGcmd({"SLOT": 0, "CANCEL": 1}))
    assert box.gcode.raw == ["// action:prompt_end"]
    box.gcode.raw = []
    box.activate_spool(0)  # put off: not asked again until restart
    assert box.gcode.raw == []


def test_calibration_runs_at_the_wastebin_and_saves_the_curve(tmp_path):
    box = make_box(tmp_path)
    box.store.set_filament("90002", dict(PETG_CF, adaptive_pa=True,
                                         max_flow=15))
    assign(box, 0, "90002")
    box.objects["print_stats"] = types.SimpleNamespace(state="standby")
    tester = types.SimpleNamespace(last_pressure_advance_curve=None)
    box.objects["pa_tester"] = tester
    box.snapshot = types.SimpleNamespace(loaded_slot=0)
    box.reactor = types.SimpleNamespace(monotonic=lambda: 0.0)
    box.heater.target = 0.0
    moves = []
    box.move_to_wastebin = lambda: moves.append(list(box.gcode.scripts))

    def run(script):
        if script.startswith("TEST_PRESSURE_ADVANCE"):
            tester.last_pressure_advance_curve = dict(
                CURVE, advance=0.3612345, max_flow=12.0)
    box.gcode.on_script = run
    box.cmd_pa_calibrate(FakeGcmd({"SLOT": 0}))
    assert moves == [[]]  # at the wastebin before heating
    assert box.gcode.scripts == [
        "M109 S250", "TEST_PRESSURE_ADVANCE FLOWS=4,8,12", "M104 S0"]
    saved = box.store.filament("90002")["pa_curve"]
    assert saved == dict(CURVE, advance=0.361235)  # no MAX_FLOW below 40
    assert box.stepper.calls[-1] == (0.361235, 0.038, 0.76, 10.0, 50.0)

    tester.last_pressure_advance_curve = None
    box.gcode.on_script = None
    with pytest.raises(BoxError, match="no usable curve"):
        box.cmd_pa_calibrate(FakeGcmd({"SLOT": 0}))
    assert box.store.filament("90002")["pa_curve"] == saved  # kept
    box.snapshot.loaded_slot = 1
    with pytest.raises(BoxError, match="load"):
        box.cmd_pa_calibrate(FakeGcmd({"SLOT": 0}))
