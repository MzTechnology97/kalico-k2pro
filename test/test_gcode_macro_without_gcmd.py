"""Probe activate/deactivate templates run when a homing move has no gcmd.

HomingMove.gcmd is optional, so G28 with Z already homed reached the load
cell probe's activate_gcode with gcmd=None and shut Klipper down.
"""

from types import SimpleNamespace

import pytest

from klippy.extras import gcode_macro


@pytest.mark.parametrize(
    "wrapper",
    [gcode_macro.TemplateWrapperJinja, gcode_macro.TemplateWrapperPython],
)
def test_run_gcode_without_gcmd_uses_the_command_context(wrapper):
    scripts = []
    template = wrapper.__new__(wrapper)
    template.gcode = SimpleNamespace(
        run_script_from_command=scripts.append,
        get_interrupt_token=lambda: None,
    )
    template.render = lambda context=None: "G4 P0"
    template._run_gcode = lambda run_script, token, context: run_script("G4 P0")
    template.run_gcode(None)
    assert scripts == ["G4 P0"]
