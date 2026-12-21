# Axis twist compensation from one line of points (K2-OpenHost)
#
# Kalico's [axis_twist_compensation] calibrates a full mesh with a fixed
# layout. A print start wants it short and over the print area: this module
# measures one line with the same two-pass calibration and stores it as a map
# that is constant across the other axis.
#
# This file may be distributed under the terms of the GNU GPLv3 license.
from . import axis_twist_compensation as twist

MIN_SAMPLES = 2
LINE_HALF_WIDTH = 1.0  # the map clamps outside it, so any width works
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
