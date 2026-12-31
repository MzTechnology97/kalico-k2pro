"""Z follows the bed that the scanner sees during the first layer."""

import math
from types import SimpleNamespace

import pytest

from klippy.extras import first_layer_tracking as tracking

PARAMS = {"min_x": 50.0, "max_x": 250.0, "min_y": 40.0, "max_y": 240.0}


def bed(x, y):
    return 0.0004 * (x - 150.0) + 0.0002 * (y - 150.0)


class Rig:
    """Printer, scanner and G-code in one; the bed rises by self.rise."""

    error = RuntimeError
    NEVER = 9e9

    def __init__(self, **options):
        self.rise = self.z_offset = self.now = 0.0
        self.coil = 58.0
        self.sessions = 0
        self.connected = True
        self.events = {}
        self.host_mcu = SimpleNamespace(
            get_non_critical_disconnect_event_name=lambda: "scanner lost"
        )
        self.adjusts, self.info, self.callbacks = [], [], []
        mesh = SimpleNamespace(get_mesh_params=lambda: PARAMS, calc_z=bed)
        scan = SimpleNamespace(
            offset=SimpleNamespace(x=0.0, y=18.0),
            calculate_sample_distance=lambda sample: sample.distance,
        )
        self.objects = {
            "gcode": self,
            "bed_mesh": SimpleNamespace(get_mesh=lambda: mesh),
            "cartographer": SimpleNamespace(mcu=self, scan_mode=scan),
        }
        self.track = tracking.load_config(
            SimpleNamespace(
                get_printer=lambda: self,
                getfloat=lambda name, default, **kw: options.get(name, default),
            )
        )
        self.events["klippy:connect"]()

    def get_reactor(self):
        return self

    def register_event_handler(self, event, callback):
        self.events[event] = callback

    def lookup_object(self, name, default=None):
        return self.objects.get(name, default)

    def monotonic(self):
        return self.now

    def register_timer(self, callback):
        return callback

    def update_timer(self, timer, when):
        pass

    def pause(self, until):
        pass

    def register_command(self, name, callback, desc=None):
        self.command = callback

    def respond_info(self, message):
        self.info.append(message)

    def run_script(self, script):
        self.adjusts.append(float(script.split("Z_ADJUST=")[1].split()[0]))
        self.z_offset += self.adjusts[-1]

    def run_script_from_command(self, script):
        place = {"X": 0.0, "Y": 0.0, "Z": 0.0}
        for line in script.split("\n"):
            if not line.startswith("G1"):
                continue
            goal = {**place, **{w[0]: float(w[1:]) for w in line.split()[1:]}}
            for i in range(200 if goal["X"] != place["X"] else 0):
                x = place["X"] + (goal["X"] - place["X"]) * i / 200.0
                self.sample(x, goal["Y"], goal["Z"])
            place = goal

    def start_session(self, condition):
        if not self.connected:
            raise RuntimeError("Cartographer MCU is disconnected")
        self.sessions += 1
        return self

    def __exit__(self, *args):
        self.sessions -= 1
        if not self.connected:
            raise RuntimeError("Cartographer MCU is disconnected")

    def register_callback(self, callback):
        self.callbacks.append(callback)

    def unregister_callback(self, callback):
        self.callbacks.remove(callback)

    def sample(self, x, y, height):
        z = height + bed(x, y)
        # local scanner error, and it reads higher with a warm coil
        ripple = 0.015 * math.sin(x / 20.0) * math.cos(y / 25.0)
        seen = bed(x, y + 18.0) + ripple + self.rise
        seen += 0.001 * (self.coil - 58.0)
        sample = SimpleNamespace(
            position=SimpleNamespace(x=x, y=y, z=z),
            distance=z - seen,
            temperature=self.coil,
        )
        for callback in list(self.callbacks):
            callback(sample)

    def run(self, **params):
        self.command(
            SimpleNamespace(
                get=params.get,
                get_int=params.get,
                error=RuntimeError,
                respond_info=self.info.append,
            )
        )

    def print_window(
        self, height=0.2, samples=1000, x=60.0, size=180, depth=150
    ):
        for i in range(samples):
            self.sample(x + i % size, 60.0 + i % depth, height + self.z_offset)
        self.now += 30.0
        return self.track._update(self.now)


def test_follows_the_bed_and_ignores_scanner_and_coil_errors():
    rig = Rig(coil_drift=0.001)
    rig.run(ACTION="START")
    rig.coil = 78.0
    rig.print_window()
    assert rig.adjusts == []  # nothing moved: bias and coil are removed
    for rise in (0.004, 0.012, 0.021, 0.021):
        rig.rise = rise
        rig.print_window()
    assert rig.z_offset == pytest.approx(0.020)
    assert rig.track.get_status(0.0) == {
        "state": "tracking",
        "drift": pytest.approx(0.021, abs=1e-4),
        "applied": pytest.approx(0.020),
    }


def test_moving_to_another_part_is_not_a_movement_of_the_bed():
    rig = Rig()
    rig.run(ACTION="START")
    for x in (60.0, 85.0, 110.0, 150.0, 200.0):
        rig.print_window(x=x, size=20, depth=30)
        assert abs(rig.track.drift) < 0.003
    assert rig.adjusts == []


def test_never_lowers_the_nozzle_below_the_start():
    rig = Rig()
    rig.run(ACTION="START")
    for rise in (-0.012, 0.01, -0.02, -0.02):
        rig.rise = rise
        rig.print_window()
        assert rig.z_offset >= -1e-9
    assert rig.z_offset == pytest.approx(0.0)


def test_limits_each_step_and_the_total():
    rig = Rig(max_adjust=0.03)
    rig.run(ACTION="START")
    rig.rise = 0.08
    for _ in range(6):
        rig.print_window()
    assert max(rig.adjusts) <= 0.01 + 1e-9
    assert rig.z_offset == pytest.approx(0.03)


def test_stops_after_the_first_layer_and_releases_the_scanner():
    rig = Rig()
    rig.run(ACTION="START")
    rig.print_window()
    rig.rise = 0.05  # the second layer must not be corrected
    for _ in range(21):
        last = rig.print_window(height=0.36)
    assert last == rig.NEVER
    assert rig.adjusts == []
    assert rig.track.state == "done"
    assert rig.sessions == 0 and rig.callbacks == []


def test_waits_for_the_first_layer_and_reports_only_on_request():
    rig = Rig()
    rig.run(ACTION="START", REPORT_ONLY=1)
    for _ in range(10):  # nozzle heating and purging: nothing over the mesh
        assert rig.print_window(samples=0) != rig.NEVER
    rig.rise = 0.02
    rig.print_window()
    assert rig.adjusts == []
    assert rig.track.drift == pytest.approx(0.02, abs=1e-4)
    rig.run(ACTION="STOP")
    assert rig.sessions == 0


def test_a_lost_scanner_keeps_the_last_z_and_the_print_goes_on():
    rig = Rig()
    rig.run(ACTION="START")
    rig.rise = 0.01
    rig.print_window()
    rig.connected = False
    rig.events["scanner lost"]()
    assert rig.track.state == "done"
    assert "scanner disconnected" in rig.info[-1]
    assert rig.track._update(rig.now + 30.0) == rig.NEVER
    rig.run(ACTION="STOP")  # the end of the print
    assert rig.z_offset == pytest.approx(0.01)
    assert rig.sessions == 0 and rig.callbacks == []
    rig.run(ACTION="START")  # still unplugged: skipped, not an error
    assert "skipped: Cartographer MCU is disconnected" in rig.info[-1]


def test_a_part_too_small_for_the_scanner_still_prints(monkeypatch):
    monkeypatch.setitem(PARAMS, "max_y", 55.0)
    rig = Rig()
    rig.run(ACTION="START")
    assert rig.info == ["First layer tracking skipped: the mesh is too small"]
    assert rig.track.state == "off" and rig.sessions == 0


def test_missing_scanner_or_mesh_is_a_clear_error():
    rig = Rig()
    rig.objects["bed_mesh"] = SimpleNamespace(get_mesh=lambda: None)
    with pytest.raises(RuntimeError, match="active bed mesh"):
        rig.run(ACTION="START")
    assert rig.sessions == 0  # the scanner is released on errors too
    del rig.objects["cartographer"]
    with pytest.raises(RuntimeError, match="needs a Cartographer"):
        rig.run(ACTION="START")
