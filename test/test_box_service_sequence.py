import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "klippy"))

from extras.box import Box, BoxSnapshot  # noqa: E402
from extras.box_change import BoxChangeEngine  # noqa: E402


class Recorder:
    def __init__(self):
        self.steps = []

    def run_script_from_command(self, script):
        self.steps.append(script)


def make_engine(steps):
    engine = BoxChangeEngine.__new__(BoxChangeEngine)
    engine.gcode = steps
    engine._start_heat = lambda temperature: steps.steps.append("heat %d" % temperature)
    engine._enter_service = lambda request: None
    engine._check_abort = lambda *args: None
    engine._move_to_wastebin = lambda request: steps.steps.append("wastebin")
    engine._wait_for_heat = (
        lambda gcmd, temperature, generation: steps.steps.append("wait %d" % temperature))
    return engine


def test_heat_wait_happens_over_the_wastebin():
    # Unload and slot change: heat first, home, travel, then wait there.
    steps = Recorder()
    make_engine(steps)._start_heat_and_wait_at_wastebin(None, 250, 0)
    assert steps.steps == [
        "heat 250", "HOME_IF_NEEDED AXIS=XY", "wastebin", "wait 250"]



def test_a_short_prime_still_gets_two_snap_and_clean_cycles():
    steps = Recorder()
    engine = make_engine(steps)
    engine.box = types.SimpleNamespace(
        flush_clean_snap=lambda fan_after: steps.steps.append("snap"))
    engine._purge_moves(20.0, 300.0, 0, 0)
    # The first chunk also refills the 3 mm snap retract.
    assert steps.steps == [
        "G1 E13.0000 F300.0", "snap", "G1 E10.0000 F300.0", "snap"]


def test_heated_unload_cleans_the_nozzle_before_the_heater_goes_off():
    steps = Recorder()
    engine = make_engine(steps)
    live = types.SimpleNamespace(loaded_slot=0, filament_detected=True)
    engine.box = types.SimpleNamespace(
        fault_generation=0,
        read_live_state=lambda: live,
        is_physical_slot=lambda slot: True,
        filament_sensor_enabled=lambda: True,
        disable_filament_sensor=lambda: None,
        enable_filament_sensor=lambda: None,
        move_to_wastebin=lambda: steps.steps.append("wastebin"),
        physical_unload=lambda **_kw: steps.steps.append("unload"),
        nozzle_clean=lambda: steps.steps.append("clean"),
        park_on_pad=lambda: steps.steps.append("park"),
    )
    engine._remember_hotend_filament = lambda slot: None
    engine._purge_temperature = lambda source, target: 240
    engine._cutter_ready = lambda: False
    engine._start_heat_and_wait_at_wastebin = lambda *args: None
    engine._clear_active_spool = lambda slot: None
    engine._info = lambda gcmd, msg: None
    engine.unload(None)
    assert steps.steps == ["wastebin", "unload", "clean", "M104 S0", "park"]

class GcmdError(Exception):
    pass


class FakeGcmd:
    def __init__(self, **params):
        self.params = params
        self.messages = []

    def get_int(self, name, default=None, minval=None, maxval=None):
        return int(self.params.get(name, default)) if name in self.params else default

    def error(self, msg):
        return GcmdError(msg)

    def respond_info(self, msg, log=True):
        self.messages.append(msg)


class FakeDriver:
    def __init__(self, mask):
        self.mask = mask

    def query_slot_mask(self, timeout=0.5):
        return types.SimpleNamespace(value=self.mask)


def make_box(loaded_slot, mask=0b1111, loaded_mask=0):
    box = Box.__new__(Box)
    box.drivers = {1: FakeDriver(mask)}
    box.snapshot = BoxSnapshot(
        slot_mask=mask, loaded_slot=loaded_slot, loaded_mask=loaded_mask)
    box.reads = []
    box._require_reply = lambda reply, label: reply
    box._force_rfid_results = (
        lambda address, driver, selected, reason, **_kw: box.reads.append(selected)
        or {s for s in range(4) if selected & (1 << s)})
    box._read_rfid_remaining = lambda slot: None
    box._info = lambda gcmd, msg: gcmd.respond_info(msg)
    return box


def test_reread_of_the_slot_loaded_in_the_printhead_is_refused():
    box = make_box(loaded_slot=0)
    with pytest.raises(GcmdError, match="loaded toward the printhead"):
        box.cmd_rfid_read_slot(FakeGcmd(SLOT=0))
    assert box.reads == []


def test_reread_of_a_slot_fed_out_of_the_cfs_is_refused():
    box = make_box(loaded_slot=-1, loaded_mask=0b1000)
    with pytest.raises(GcmdError, match="loaded toward the printhead"):
        box.cmd_rfid_read_slot(FakeGcmd(SLOT=3))
    assert box.reads == []


def test_reread_of_another_slot_still_works():
    box = make_box(loaded_slot=0)
    gcmd = FakeGcmd(SLOT=2)
    box.cmd_rfid_read_slot(gcmd)
    assert box.reads == [0b0100]


def test_refresh_skips_the_loaded_slot():
    box = make_box(loaded_slot=1)
    gcmd = FakeGcmd()
    box.cmd_info_refresh(gcmd)
    assert box.reads == [0b1101]
    assert any("T1 is loaded toward the printhead" in m for m in gcmd.messages)


def test_refresh_with_nothing_loaded_reads_every_slot():
    box = make_box(loaded_slot=-1)
    box.cmd_info_refresh(FakeGcmd())
    assert box.reads == [0b1111]


def test_box_units_report_the_state_payload_length():
    box = make_box(loaded_slot=-1)
    box.box_replies = {1: types.SimpleNamespace(
        status=0, box_state=2, temp_c=31, humidity_pct=38,
        payload=bytes([31, 38, 0, 2]))}
    box._global_slot = lambda address, local: (address - 1) * 4 + local
    units = box._box_unit_statuses()
    assert units[0]["state_payload_bytes"] == 4
    box.box_replies[1].payload = bytes(6)
    assert box._box_unit_statuses()[0]["state_payload_bytes"] == 6
    box.box_replies = {}
    assert box._box_unit_statuses()[0]["state_payload_bytes"] is None


def test_nozzle_clean_scrapes_each_wiper_row_then_scrubs_the_pad():
    from extras import box as box_module

    moves = []
    box = Box.__new__(Box)
    box.printer = types.SimpleNamespace(
        lookup_object=lambda name: types.SimpleNamespace(wait_moves=lambda: None))
    box.gcode = Recorder()
    box.move_to_wastebin = lambda: None
    box._service_move = lambda x=None, y=None, velocity=None: moves.append(
        (x, y, velocity))
    box.clean_pad_left_x, box.clean_pad_right_x = 155.0, 168.0
    box.clean_pad_front_y, box.clean_pad_back_y = 324.0, 332.0
    box.clean_pad_passes = 1
    box.clean_scraper_front_y = 330.0
    box.clean_wiper_center_x = None
    box.clean_velocity, box.clean_scraper_velocity = 9000.0, 4800.0
    box.travel_velocity = 18000.0
    box.wastebin_x, box.wastebin_y = 124.0, 329.0
    box.clean_scraper_left_x = 134.0
    saved = box_module.save_motion_limits, box_module.restore_motion_limits
    box_module.save_motion_limits = lambda *a, **k: None
    box_module.restore_motion_limits = lambda *a, **k: None
    try:
        box.nozzle_clean()
    finally:
        box_module.save_motion_limits, box_module.restore_motion_limits = saved
    rows = [y for x, y, v in moves if x is None and v == 4800.0]
    assert rows == [332.0, 331.0, 330.0, 332.0]  # back row again to exit
    strokes = [x for x, y, v in moves if y is None and v == 4800.0]
    # Back row to the wastebin (flap lever), rows in front stop at X134.
    assert strokes == (
        [168.0] + [124.0, 155.0] * 3 + [134.0, 155.0] * 6 + [124.0])
    # Pad scrub first, from its back right corner; the scraper comes last
    # and its final stroke ends over the wastebin.
    assert moves[:2] == [(None, 332.0, 18000.0), (168.0, None, 4800.0)]
    assert moves.index((155.0, None, 9000.0)) < moves.index((None, 332.0, 4800.0))
    assert moves[-3:] == [
        (None, 332.0, 4800.0), (124.0, None, 4800.0), (None, 329.0, 18000.0)]
    # Left of X134 the head is only ever on the back row (flap lever).
    x = y = None
    for mx, my, _v in moves:
        x, y = (mx if mx is not None else x), (my if my is not None else y)
        if x is not None and x < 134.0 and y is not None and y > 329.0:
            assert y == 332.0


def test_nozzle_clean_returns_to_the_start_only_when_asked():
    position = [150.0, 151.7, 2.156, 7.0]
    returns = []
    objects = {
        "toolhead": types.SimpleNamespace(get_position=lambda: list(position)),
        "extended_zone_transform": types.SimpleNamespace(
            manual_move=lambda coord, speed: returns.append((coord, speed)))}
    box = Box.__new__(Box)
    box.printer = types.SimpleNamespace(lookup_object=objects.__getitem__)
    box.travel_velocity = 18000.0
    box.nozzle_clean = lambda: position.__setitem__(slice(0, 3), [124.0, 329.0, 2.3])
    for value in (0, 1):
        position[:3] = [150.0, 151.7, 2.156]
        box.cmd_nozzle_clean(types.SimpleNamespace(
            get_int=lambda name, default, **kw: value))
        assert returns == [([150.0, 151.7, 2.156], 300.0)] * value


def test_wiper_scrub_and_pad_park():
    from extras import box as box_module

    moves = []
    box = Box.__new__(Box)
    box.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=0: (
            None if name == "fan"
            else types.SimpleNamespace(
                wait_moves=lambda: None,
                get_status=lambda t: {"can_extrude": True})))
    box.reactor = types.SimpleNamespace(monotonic=lambda: 0.0)
    box.retract_velocity = 3000.0
    box.gcode = Recorder()
    box.move_to_wastebin = lambda: None
    box._service_move = lambda x=None, y=None, velocity=None: moves.append((x, y))
    box.clean_pad_left_x, box.clean_pad_right_x = 155.0, 168.0
    box.clean_pad_front_y, box.clean_pad_back_y = 324.0, 332.0
    box.clean_pad_passes = 1
    box.clean_scraper_front_y = 332.0
    box.clean_wiper_center_x = 146.0
    box.clean_pad_park = True
    box.clean_velocity, box.clean_scraper_velocity = 9000.0, 4800.0
    box.travel_velocity = 18000.0
    box.wastebin_x, box.wastebin_y = 124.0, 329.0
    box.clean_scraper_left_x = 134.0
    saved = box_module.save_motion_limits, box_module.restore_motion_limits
    box_module.save_motion_limits = lambda *a, **k: None
    box_module.restore_motion_limits = lambda *a, **k: None
    try:
        box.nozzle_clean()
        clean_moves = list(moves)
        del moves[:]
        box.park_on_pad()
    finally:
        box_module.save_motion_limits, box_module.restore_motion_limits = saved
    start = clean_moves.index((146.0, 332.0))
    assert clean_moves[start + 1:start + 7] == [(None, 329.0), (None, 332.0)] * 3
    circle = clean_moves[start + 8:start + 8 + 48]
    assert all(144.0 - 1e-6 <= x <= 148.0 + 1e-6 for x, y in circle)
    assert all(328.0 - 1e-6 <= y <= 332.0 + 1e-6 for x, y in circle)
    assert clean_moves[-4:] == [
        (146.0, 332.0), (None, 332.0), (124.0, None), (None, 329.0)]
    assert moves == [(None, 332.0), (161.5, None)]
    # Hot nozzle: pressure relieved before it rests on the pad.
    assert "G1 E-3.0 F3000" in box.gcode.steps


@pytest.mark.parametrize(
    "state, target, temp, fan, expect_off, keeps_polling",
    [
        ("standby", 0.0, 200.0, 1.0, False, True),
        ("standby", 0.0, 55.0, 1.0, True, False),
        ("standby", 240.0, 200.0, 1.0, True, False),
        ("standby", 0.0, 55.0, 0.4, False, False),
        ("printing", 0.0, 200.0, 1.0, False, False),
    ],
)
def test_park_fan_turns_off_when_cool(
        state, target, temp, fan, expect_off, keeps_polling):
    calls = []
    objects = {
        "print_stats": types.SimpleNamespace(state=state),
        "extruder": types.SimpleNamespace(
            get_status=lambda t: {"target": target, "temperature": temp}),
        "fan": types.SimpleNamespace(
            get_status=lambda t: {"value": fan},
            fan=types.SimpleNamespace(set_speed=calls.append)),
    }
    box = Box.__new__(Box)
    box.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=None: objects[name])
    box.reactor = types.SimpleNamespace(NEVER=9e99)
    box._park_fan_active = True
    result = box._park_fan_check(100.0)
    assert box._park_fan_active == keeps_polling
    assert (calls == [0.0]) == expect_off
    assert (result == 102.0) == keeps_polling


def test_snap_with_pad_wipes_hot_then_cools_over_the_wastebin():
    import contextlib

    steps = Recorder()
    box = Box.__new__(Box)
    box.printer = types.SimpleNamespace(
        lookup_object=lambda name: types.SimpleNamespace(wait_moves=lambda: None))
    box.gcode = steps
    box.clean_pad_park = True
    box.snap_fan_speed, box.snap_fan_dwell_ms = 1.0, 3000
    box.retract_velocity = 3000.0

    @contextlib.contextmanager
    def fan(speed, restore=None):
        steps.steps.append("fan %g" % speed)
        yield
        steps.steps.append("fan %g" % restore)

    box.part_fan_override = fan
    box.nozzle_clean = lambda: steps.steps.append("clean")
    box._move_to_pad = lambda: steps.steps.append("pad")
    box.move_to_wastebin = lambda: steps.steps.append("wastebin")
    box.flush_clean_snap(fan_after=0.0)
    # Wiped while soft, then cooled with the tip free over the wastebin.
    assert steps.steps[1:] == [
        "M83", "G1 E-3.0 F3000", "clean", "fan 1", "G4 P3000",
        "fan 0", "RESTORE_GCODE_STATE NAME=_box_snap_clean MOVE=0"]


@pytest.mark.parametrize("active, fan, expect_off", [
    (True, 1.0, True), (True, 0.3, False), (False, 1.0, False)])
def test_leaving_the_pad_stops_the_park_fan(active, fan, expect_off):
    calls, timers = [], []
    box = Box.__new__(Box)
    box._park_fan_active = active
    box._park_fan_timer = "timer"
    box.reactor = types.SimpleNamespace(
        NEVER=9e99, monotonic=lambda: 0.0,
        update_timer=lambda t, when: timers.append(when))
    box.printer = types.SimpleNamespace(lookup_object=lambda name: types.SimpleNamespace(
        get_status=lambda t: {"value": fan},
        fan=types.SimpleNamespace(set_speed_from_command=calls.append)))
    box._stop_park_fan()
    assert (calls == [0.0]) == expect_off
    assert timers == ([9e99] if active else [])
    assert box._park_fan_active is False


def test_park_scrubs_on_the_pad_until_the_nozzle_cools():
    from extras import box as box_module

    moves, temps = [], [200.0, 200.0, 100.0]
    box = Box.__new__(Box)
    box.printer = types.SimpleNamespace(
        lookup_object=lambda name, default=0: types.SimpleNamespace(
            wait_moves=lambda: None))
    box.reactor = types.SimpleNamespace(monotonic=lambda: 0.0)
    box.gcode = Recorder()
    box._service_move = lambda x=None, y=None, velocity=None: moves.append(
        (round(x, 6), round(y, 6)))
    box.clean_pad_left_x, box.clean_pad_right_x = 155.0, 168.0
    box.clean_pad_back_y = 332.0
    extruder = types.SimpleNamespace(
        get_status=lambda t: {"temperature": temps.pop(0)})
    saved = box_module.save_motion_limits, box_module.restore_motion_limits
    box_module.save_motion_limits = lambda *a, **k: None
    box_module.restore_motion_limits = lambda *a, **k: None
    try:
        box._scrub_pad_while_hot(extruder)
    finally:
        box_module.save_motion_limits, box_module.restore_motion_limits = saved
    # Two circles (the third reading is cool), then back on the park point.
    assert len(moves) == 2 * box_module.PARK_SCRUB_SEGMENTS + 1
    assert moves[-1] == (161.5, 332.0)
    assert moves[box_module.PARK_SCRUB_SEGMENTS - 1] == (161.5, 332.0)
    assert all(159.5 - 1e-6 <= x <= 163.5 + 1e-6 for x, y in moves)
    assert all(328.0 - 1e-6 <= y <= 332.0 + 1e-6 for x, y in moves)
