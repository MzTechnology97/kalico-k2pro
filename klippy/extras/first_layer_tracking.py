# Follow the bed with the Cartographer while the first layer prints (K2-OpenHost)
#
# The frame keeps moving while the nozzle and the motors warm it up: on a K2
# Pro the bed comes 0.02 to 0.07 mm closer to the nozzle during a long first
# layer. The scanner rides next to the nozzle and does not see plastic, so its
# readings while printing show that movement and the Z offset follows it.
#
# FIRST_LAYER_TRACK ACTION=START runs after the Z zero of a print start: a few
# fast lines just above the bed are the reference. Tracking ends by itself
# when the first layer does.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging
import math
import statistics

DECIMATE = 10  # one reading in ten (about 40/s) is plenty for a slow drift
MAX_HEIGHT = 0.6  # mm above the mesh: higher is a hop, not the first layer
LAYER_TOLERANCE = 0.04  # mm around the first layer height, baby steps included
EDGE = 1.0  # mm
# The scanner error changes over a few cm: with lines 60 mm apart the reading
# jumped 0.03 mm between two parts of the same first layer.
LINE_SPACING = 14.0  # mm
BIN_WIDTH = 12.0  # mm between reference points along a line
BIN_SAMPLES = 5
IDLE_STOP = 600.0  # s without first layer readings: a pause fits in
MAX_WINDOW_STEP = 0.01  # mm: the frame never moves this fast


class Skip(Exception):
    """This print cannot be tracked; it can still be printed."""


def _bilinear(xs, ys, grid, x, y):
    def locate(values, value):
        if len(values) == 1:
            return 0, 0, 0.0
        step = (values[-1] - values[0]) / (len(values) - 1)
        place = min(max((value - values[0]) / step, 0.0), len(values) - 1.0)
        low = min(int(place), len(values) - 2)
        return low, low + 1, place - low

    i, i2, u = locate(xs, x)
    j, j2, v = locate(ys, y)
    front = grid[j][i] * (1 - u) + grid[j][i2] * u
    back = grid[j2][i] * (1 - u) + grid[j2][i2] * u
    return front * (1 - v) + back * v


class FirstLayerTracking:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")
        self.height = config.getfloat("height", 0.3, above=0.2, below=1.0)
        self.speed = config.getfloat("speed", 150.0, above=0.0)
        self.window = config.getfloat("window", 30.0, minval=5.0)
        self.step = config.getfloat("step", 0.005, above=0.0)
        self.max_adjust = config.getfloat("max_adjust", 0.10, above=0.0)
        # A warmer coil sees the bed closer than it is, in mm/C
        self.coil_drift = config.getfloat("coil_drift", 0.0)
        self.scan = self.stream = self.session = None
        self.sink = None
        self.count = 0
        self.every = 1
        self.timer = self.reactor.register_timer(self._update)
        self._reset()
        self.printer.register_event_handler(
            "klippy:connect", self._handle_connect
        )
        self.gcode.register_command(
            "FIRST_LAYER_TRACK",
            self.cmd_FIRST_LAYER_TRACK,
            desc=self.cmd_FIRST_LAYER_TRACK_help,
        )

    def _reset(self):
        self.state = "off"
        self.reference = None
        self.layer = None
        self.drift = self.applied = 0.0
        self.report_only = False
        self.samples = []
        self.last_seen = 0.0

    def _handle_connect(self):
        carto = self.printer.lookup_object("cartographer", None)
        if carto is not None:
            self.printer.register_event_handler(
                carto.mcu.host_mcu.get_non_critical_disconnect_event_name(),
                self._handle_disconnect,
            )

    def _handle_disconnect(self):
        # Keep the last Z: after a reconnect the old reference may be wrong
        if self.state == "tracking":
            self._finish("scanner disconnected, ")

    # Readings
    def _reading(self, sample):
        """(x, y, height of the nozzle, bed error, coil temperature)"""
        position = sample.position
        mesh = self.printer.lookup_object("bed_mesh").get_mesh()
        if position is None or mesh is None:
            return None
        params = mesh.get_mesh_params()
        x, y = position.x + self.x_offset, position.y + self.y_offset
        if not (
            params["min_x"] <= x <= params["max_x"]
            and params["min_y"] <= y <= params["max_y"]
        ):
            return None
        distance = self.scan.calculate_sample_distance(sample)
        if not math.isfinite(distance):
            return None
        return (
            position.x,
            position.y,
            position.z - mesh.calc_z(position.x, position.y),
            position.z - distance - mesh.calc_z(x, y),
            sample.temperature,
        )

    def _on_sample(self, sample):
        self.count += 1
        if self.sink is None or self.count % self.every:
            return
        try:
            reading = self._reading(sample)
            if reading is not None and reading[2] < MAX_HEIGHT:
                self.sink(reading)
        except Exception:
            logging.exception("first_layer_tracking: reading failed")
            self.sink = None

    def _open(self):
        carto = self.printer.lookup_object("cartographer", None)
        if carto is None:
            raise self.gcode.error("FIRST_LAYER_TRACK needs a Cartographer")
        self.scan, self.stream = carto.scan_mode, carto.mcu
        offset = self.scan.offset
        self.x_offset, self.y_offset = offset.x, offset.y
        # The session only keeps the stream running: it never takes a sample
        try:
            self.session = self.stream.start_session(lambda sample: False)
        except Exception as error:
            raise Skip(str(error))
        self.stream.register_callback(self._on_sample)

    def _close(self):
        self.sink = None
        if self.session is not None:
            self.stream.unregister_callback(self._on_sample)
            session, self.session = self.session, None
            try:
                session.__exit__(None, None, None)
            except Exception:  # a disconnected scanner cannot be told to stop
                logging.exception("first_layer_tracking: scanner not stopped")

    # Reference
    def _measure_reference(self):
        mesh = self.printer.lookup_object("bed_mesh").get_mesh()
        if mesh is None:
            raise self.gcode.error("FIRST_LAYER_TRACK needs an active bed mesh")
        params = mesh.get_mesh_params()
        x0 = params["min_x"] + max(0.0, -self.x_offset) + EDGE
        x1 = params["max_x"] - max(0.0, self.x_offset) - EDGE
        y0 = params["min_y"] + max(0.0, -self.y_offset) + EDGE
        y1 = params["max_y"] - max(0.0, self.y_offset) - EDGE
        if x1 - x0 < 20.0 or y1 <= y0:
            raise Skip("the mesh is too small")
        count = 1 + math.ceil((y1 - y0) / LINE_SPACING)
        ys = [y0 + i * (y1 - y0) / (count - 1) for i in range(count)]
        readings = []
        self.every = 1
        self.sink = readings.append
        script = [
            "SAVE_GCODE_STATE NAME=_first_layer_tracking",
            "G90",
            "G1 Z3 F600",
            "G1 X%.2f Y%.2f F12000" % (x0, ys[0]),
            "G1 Z%.3f F600" % self.height,
        ]
        for i, y in enumerate(ys):
            begin, end = (x1, x0) if i % 2 else (x0, x1)
            for x in (begin, end):
                script.append(
                    "G1 X%.2f Y%.2f F%.0f" % (x, y, self.speed * 60.0)
                )
        script += [
            "G1 Z3 F600",
            "RESTORE_GCODE_STATE NAME=_first_layer_tracking",
            "M400",
        ]
        self.gcode.run_script_from_command("\n".join(script))
        self.reactor.pause(self.reactor.monotonic() + 0.3)
        self.sink = None
        bins = math.ceil((x1 - x0) / BIN_WIDTH)
        width = (x1 - x0) / bins
        xs = [x0 + (i + 0.5) * width for i in range(bins)]
        grid = []
        for y in ys:
            row = []
            for x in xs:
                values = [
                    r[3]
                    for r in readings
                    if abs(r[1] - y) < 1.0 and abs(r[0] - x) <= width / 2.0
                ]
                if len(values) < BIN_SAMPLES:
                    raise Skip(
                        "only %d scanner readings near X%.0f Y%.0f"
                        % (len(values), x, y)
                    )
                row.append(statistics.median(values))
            grid.append(row)
        coil = statistics.median(r[4] for r in readings)
        return xs, ys, grid, coil

    # Tracking
    def _track(self, reading):
        x, y, height, error, coil = reading
        if self.layer is not None and (
            abs(height - self.applied - self.layer) > LAYER_TOLERANCE
        ):
            return
        xs, ys, grid, coil_start = self.reference
        self.samples.append(
            (
                height,
                error
                - _bilinear(xs, ys, grid, x, y)
                - self.coil_drift * (coil - coil_start),
                coil,
            )
        )

    def _update(self, eventtime):
        if self.state != "tracking":
            return self.reactor.NEVER
        samples, self.samples = self.samples, []
        if len(samples) < 40:
            # Purge, pause or layer change; the second layer never matches
            if self.layer and eventtime - self.last_seen > IDLE_STOP:
                self._finish()
                return self.reactor.NEVER
            return eventtime + self.window
        self.last_seen = eventtime
        if self.layer is None:
            self.layer = statistics.median(s[0] for s in samples)
        self.drift = statistics.median(s[1] for s in samples)
        logging.info(
            "first_layer_tracking: bed moved %.4f mm, applied %.4f, coil %.1fC",
            self.drift,
            self.applied,
            statistics.median(s[2] for s in samples),
        )
        # Only upwards: a warming frame brings the bed closer, and lower
        # readings come from a coil that is still heating up
        target = min(max(self.drift, 0.0), self.max_adjust)
        change = round((target - self.applied) / self.step) * self.step
        change = min(max(change, -MAX_WINDOW_STEP), MAX_WINDOW_STEP)
        if change and not self.report_only:
            self.applied += change
            try:
                self.gcode.run_script(
                    "SET_GCODE_OFFSET Z_ADJUST=%.4f MOVE=1" % change
                )
            except Exception:
                logging.exception("first_layer_tracking: Z adjust failed")
                self._finish()
                return self.reactor.NEVER
        return eventtime + self.window

    def _finish(self, reason=""):
        self.state = "done"
        self._close()
        self.gcode.respond_info(
            "First layer tracking: %sthe bed moved %+.3f mm, Z corrected by"
            " %+.3f mm" % (reason, self.drift, self.applied)
        )

    cmd_FIRST_LAYER_TRACK_help = (
        "Follow the bed with the scanner during the first layer:"
        " ACTION=START after the Z zero, ACTION=STOP to end early"
    )

    def cmd_FIRST_LAYER_TRACK(self, gcmd):
        action = gcmd.get("ACTION", "START").upper()
        if action not in ("START", "STOP"):
            raise gcmd.error("ACTION must be START or STOP")
        if self.state == "tracking":
            self._finish()
        if action == "STOP":
            return
        self._reset()
        self.report_only = bool(gcmd.get_int("REPORT_ONLY", 0))
        try:
            self._open()
            self.reference = self._measure_reference()
        except Skip as reason:
            self._close()
            gcmd.respond_info("First layer tracking skipped: %s" % reason)
            return
        except Exception:
            self._close()
            raise
        self.every = DECIMATE
        self.sink = self._track
        self.state = "tracking"
        self.last_seen = self.reactor.monotonic()
        self.reactor.update_timer(self.timer, self.last_seen + self.window)

    def get_status(self, eventtime):
        return {
            "state": self.state,
            "drift": round(self.drift, 4),
            "applied": round(self.applied, 4),
        }


def load_config(config):
    return FirstLayerTracking(config)
