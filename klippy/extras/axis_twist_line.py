# Axis twist compensation from one line of points (K2-OpenHost)
#
# Kalico's [axis_twist_compensation] calibrates a full mesh with a fixed
# layout. A print start wants it short and over the print area: this module
# measures one line with the same two-pass calibration and stores it as a map
# that is constant across the other axis.
#
# BED_MESH_TOUCH_CORRECT is the two-axis version for a print start: a coarse
# grid of nozzle contacts corrects the active, densely scanned bed mesh.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import math
import statistics
from types import SimpleNamespace

from . import axis_twist_compensation as twist

MIN_SAMPLES = 2
LINE_HALF_WIDTH = 1.0  # the map clamps outside it, so any width works
EDGE = 10.0  # mm of mesh margin around the parts, not worth a contact
MAX_CORRECTION = 0.15  # mm from the median: more is dirt or a bad contact
LAYOUT_PARAMS = ("AXIS", "START", "END", "LINE", "SAMPLE_COUNT")


class LineLayout:
    """Stands in for CompensationMesh in a calibration: one row of points."""

    settings = {}

    def __init__(self, axis, start, end, line, count):
        self.axis = axis
        self.start, self.end, self.line, self.count = start, end, line, count
        step = (end - start) / (count - 1)
        along = [start + i * step for i in range(count)]
        if axis == "x":
            self.points = [(value, line) for value in along]
        else:
            self.points = [(line, value) for value in along]

    def build_difference(self, target, reference, name, error):
        if len(target) != self.count or len(reference) != self.count:
            raise error("Incomplete compensation calibration")
        differences = [r - t for t, r in zip(target, reference)]
        mean = sum(differences) / self.count
        values = [value - mean for value in differences]
        across = (self.line - LINE_HALF_WIDTH, self.line + LINE_HALF_WIDTH)
        if self.axis == "x":
            x_range, y_range = (self.start, self.end), across
            rows = [values, values]
        else:
            x_range, y_range = across, (self.start, self.end)
            rows = [[value, value] for value in values]
        params = {
            "min_x": x_range[0],
            "max_x": x_range[1],
            "min_y": y_range[0],
            "max_y": y_range[1],
            "x_count": len(rows[0]),
            "y_count": len(rows),
            "mesh_x_pps": 0,
            "mesh_y_pps": 0,
            "algo": "direct",
            "tension": 0.2,
        }
        twist.bed_mesh.verify_mesh_params(params, error)
        return twist.CompensationMesh.build(params, rows, name, error)


class LineCalibration(twist.Calibration):
    """Kalico's two-pass calibration over a line layout.

    Built for one command: it runs to the end or raises inside start(), which
    restores the previous map, so it needs none of the event handlers.
    """

    def __init__(self, compensation, layout):
        self.compensation = compensation
        self.printer = compensation.printer
        self.config = compensation.config
        self.layout = layout
        self.helper = None
        self.completion = None
        self.previous_mesh = None


class TouchPass(twist.Calibration):
    """One measuring pass with the travel settings of [bed_mesh]."""

    def __init__(self, config):
        self.printer = config.get_printer()
        self.config = config.getsection("bed_mesh")
        self.helper = None


def _touch_axis(low, high, spacing, most):
    edge = min(EDGE, (high - low) / 4)
    low, high = low + edge, high - edge
    count = min(max(math.ceil((high - low) / spacing) + 1, 3), most)
    return [low + i * (high - low) / (count - 1) for i in range(count)]


class AxisTwistLine:
    """Created by axis_twist_compensation.load_config for its manager."""

    def __init__(self, manager):
        self.manager = manager
        self.printer = manager.printer
        self.probe_list = manager.probe_list
        gcode = self.printer.lookup_object("gcode")
        gcode.register_command(
            "AXIS_TWIST_COMPENSATION_LINE",
            self.cmd_LINE,
            desc="Calibrate a probe's twist compensation along one line",
        )
        gcode.register_command(
            "AXIS_TWIST_COMPENSATION_CLEAR",
            self.cmd_CLEAR,
            desc="Drop the active twist compensation map of one or all probes",
        )
        gcode.register_command(
            "BED_MESH_TOUCH_CORRECT",
            self.cmd_TOUCH_CORRECT,
            desc="Correct the active bed mesh with a coarse grid of contacts",
        )
        self.printer.register_event_handler(
            "klippy:connect", self._handle_connect
        )

    def _handle_connect(self):
        # Kalico gives a legacy line calibration to the default probe. The
        # lines were measured for the probe beside the nozzle: a default probe
        # at the nozzle has no twist, so the map moves to the offset probes.
        manager = self.manager
        default = self.probe_list.get_default_probe()
        if default is None or any(default.get_offsets()[:2]):
            return
        compensation = manager.maps.get(default.probe_name)
        if compensation is None or compensation.mesh is None:
            return
        if compensation.config.get("points", None) is not None:
            return  # calibrated for this probe, not imported
        compensation.mesh = None
        for selected in self.probe_list.get_all().values():
            if not any(selected.get_offsets()[:2]):
                continue
            other = manager.maps.get(selected.probe_name)
            if other is not None and other.mesh is not None:
                continue
            mesh = twist._import_legacy_mesh(manager.config, selected)
            if mesh is None:
                continue
            if other is None:
                other = manager._create_compensation(
                    selected, self.printer.config_error
                )
            other.mesh = mesh

    def _default(self, gcmd, param, option):
        value = gcmd.get_float(
            param, self.manager.config.getfloat(option, None)
        )
        if value is None:
            raise gcmd.error(
                "%s is required: [axis_twist_compensation] has no %s"
                % (param, option)
            )
        return value

    def cmd_LINE(self, gcmd):
        axis = gcmd.get("AXIS", "X").lower()
        if axis not in ("x", "y"):
            raise gcmd.error("AXIS must be X or Y")
        other = "y" if axis == "x" else "x"
        start = self._default(gcmd, "START", "calibrate_start_" + axis)
        end = self._default(gcmd, "END", "calibrate_end_" + axis)
        line = self._default(gcmd, "LINE", "calibrate_" + other)
        count = gcmd.get_int("SAMPLE_COUNT", 5, minval=MIN_SAMPLES)
        if end <= start:
            raise gcmd.error("END must be above START")
        selected = self.probe_list.get_command_probe(gcmd)
        compensation = self.manager.maps.get(selected.probe_name)
        if compensation is None:
            compensation = self.manager._create_compensation(
                selected, gcmd.error
            )
        if compensation._calibration is not None and (
            compensation._calibration.is_calibrating()
        ):
            raise gcmd.error("An axis twist calibration is already in progress")
        reference_name = gcmd.get(
            "REFERENCE_PROBE",
            compensation.config.get("reference_probe", "manual"),
        )
        if reference_name.lower() == "manual":
            raise gcmd.error(
                "A line calibration needs a reference probe: "
                "pass REFERENCE_PROBE"
            )
        reference = self.probe_list.get_command_probe(
            gcmd,
            default_probe_name=reference_name,
            param_name="REFERENCE_PROBE",
        )
        if reference is selected:
            raise gcmd.error("Compensation probe cannot reference itself")
        # The layout parameters are not probe parameters: the two passes get
        # a command without them.
        params = {
            key: value
            for key, value in gcmd.get_command_parameters().items()
            if key not in LAYOUT_PARAMS
        }
        command = gcmd.create_subcommand(
            gcmd.get_command(), gcmd.get_commandline(), params
        )
        layout = LineLayout(axis, start, end, line, count)
        LineCalibration(compensation, layout).start(command, reference)

    def cmd_CLEAR(self, gcmd):
        name = gcmd.get("PROBE", None)
        for probe_name, compensation in self.manager.maps.items():
            if name is None or name == probe_name:
                compensation.mesh = None

    def cmd_TOUCH_CORRECT(self, gcmd):
        spacing = gcmd.get_float("GRID_SPACING", 70.0, above=0.0)
        most = gcmd.get_int("GRID_MAX", 4, minval=3, maxval=6)
        bed_mesh = self.printer.lookup_object("bed_mesh", None)
        scan = bed_mesh.get_mesh() if bed_mesh is not None else None
        if scan is None:
            raise gcmd.error("BED_MESH_TOUCH_CORRECT: no active bed mesh")
        reference = bed_mesh.bmc.zero_ref_pos
        if reference is None:
            raise gcmd.error(
                "BED_MESH_TOUCH_CORRECT needs zero_reference_position in "
                "[bed_mesh]"
            )
        selected = self.probe_list.get_command_probe(gcmd)
        if any(selected.get_offsets()[:2]):
            raise gcmd.error(
                "BED_MESH_TOUCH_CORRECT needs a probe at the nozzle"
            )
        params = scan.get_mesh_params()
        xs = _touch_axis(params["min_x"], params["max_x"], spacing, most)
        ys = _touch_axis(params["min_y"], params["max_y"], spacing, most)
        points = [
            (x, y)
            for row, y in enumerate(ys)
            for x in (xs[::-1] if row % 2 else xs)
        ]
        # The mesh is zero where the nozzle homes Z. A small print's mesh may
        # not reach that point: then touch it too.
        outside = not (
            params["min_x"] <= reference[0] <= params["max_x"]
            and params["min_y"] <= reference[1] <= params["max_y"]
        )
        extra = [tuple(reference)] * 3 if outside else []
        layout = SimpleNamespace(points=points + extra)
        touches = TouchPass(self.manager.config)
        bed_mesh.set_mesh(None)
        try:
            heights = touches.get_values(
                gcmd, touches.measure_mesh(gcmd, selected, layout), layout
            )
            mesh, low, high = self._correct(
                gcmd, scan, xs, ys, dict(zip(points, heights))
            )
            if outside:
                zero = statistics.median(heights[len(points) :])
            else:
                zero = mesh.calc_z(*reference)
            mesh.build_mesh(
                [[z - zero for z in row] for row in mesh.get_probed_matrix()]
            )
        except Exception:
            bed_mesh.set_mesh(scan)
            raise
        bed_mesh.set_mesh(mesh)
        gcmd.respond_info(
            "Bed mesh corrected with %d nozzle contacts: %+.3f to %+.3f mm"
            % (len(points), low, high)
        )

    def _correct(self, gcmd, scan, xs, ys, heights):
        rows = [[heights[(x, y)] - scan.calc_z(x, y) for x in xs] for y in ys]
        middle = statistics.median(z for row in rows for z in row)
        low = min(map(min, rows)) - middle
        high = max(map(max, rows)) - middle
        if max(-low, high) > MAX_CORRECTION:
            raise gcmd.error(
                "BED_MESH_TOUCH_CORRECT: a contact is %.3f mm off the scan; "
                "clean the nozzle and the plate" % max(-low, high)
            )
        params = scan.get_mesh_params()
        # Outside the contacts the correction keeps its value at their edge.
        grid = dict(
            params,
            min_x=xs[0],
            max_x=xs[-1],
            min_y=ys[0],
            max_y=ys[-1],
            x_count=len(xs),
            y_count=len(ys),
            mesh_x_pps=9,
            mesh_y_pps=9,
            algo="lagrange",
        )
        name = scan.get_profile_name()
        build = twist.CompensationMesh.build
        correction = build(grid, rows, name, gcmd.error)
        step_x = (params["max_x"] - params["min_x"]) / (params["x_count"] - 1)
        step_y = (params["max_y"] - params["min_y"]) / (params["y_count"] - 1)
        matrix = [
            [
                z
                + correction.calc_z(
                    params["min_x"] + i * step_x, params["min_y"] + j * step_y
                )
                for i, z in enumerate(row)
            ]
            for j, row in enumerate(scan.get_probed_matrix())
        ]
        return build(params, matrix, name, gcmd.error), low, high
