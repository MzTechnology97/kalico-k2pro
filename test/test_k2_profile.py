"""Load the K2 Pro profiles in Klippy batch mode, without the printer.

The K2 MCUs run Creality firmware, so the data dictionaries come from the
reference printer (test/dictionaries/k2pro, SAVE_MCU_DICTIONARIES). This
catches an upstream change that breaks a K2 module or the profile before it
reaches a printer, like the duplicate "probe" registration of the 2026-10-25
sync.
"""

import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DICTS = ROOT / "test" / "dictionaries" / "k2pro"
# Kalico built for the K2 boards (config/k2/firmware, scripts/k2_mcu_firmware.py)
KALICO_DICTS = ROOT / "test" / "dictionaries" / "k2pro-kalico"
# config/k2/reference/ is a partial snapshot for the docs, not loadable
CONFIG = ROOT / "config" / "k2" / "printer.cfg"

FATAL = (
    "Config error",
    "Internal error",
    "Unhandled exception",
    "Transition to shutdown state",
)

# The profile opens the RS-485 bus and talks to the T113: on a printer host
# Klippy would use the real devices next to the running Klipper.
pytestmark = pytest.mark.skipif(
    os.path.exists("/dev/k2-rs485"), reason="running on a K2-OpenHost host"
)


def test_k2_profile_loads(tmp_path):
    _load_profile(tmp_path, CONFIG, DICTS)


def test_k2_profile_loads_with_kalico_mcu_firmware(tmp_path):
    # The profile with macros/native_mcu.cfg in place of prtouch.cfg
    config_dir = tmp_path / "k2"
    shutil.copytree(CONFIG.parent, config_dir)
    printer_cfg = config_dir / "printer.cfg"
    text = printer_cfg.read_text()
    assert "[include macros/prtouch.cfg]" in text
    printer_cfg.write_text(
        text.replace(
            "[include macros/prtouch.cfg]", "[include macros/native_mcu.cfg]"
        )
    )
    log = _load_profile(tmp_path, printer_cfg, KALICO_DICTS)
    assert "main MCU runs Kalico firmware" in log, log[-6000:]


def _load_profile(tmp_path, config, dicts):
    home = tmp_path / "home"
    # macros/: the save_variables file of START_PRINT lives there
    for sub in ("config/macros", "gcodes", "logs"):
        (home / "printer_data" / sub).mkdir(parents=True)
    gcode = tmp_path / "test.gcode"
    gcode.write_text("G4 P100\n")
    args = [
        sys.executable,
        "-m",
        "klippy",
        str(config),
        "-i",
        str(gcode),
        "-o",
        str(tmp_path / "out.serial"),
        "-v",
        "-d",
        str(dicts / "mcu.dict"),
        "-d",
        "nozzle_mcu=%s" % (dicts / "nozzle_mcu.dict",),
        "-d",
        "rpi=%s" % (dicts / "rpi.dict",),
    ]
    proc = subprocess.run(
        args,
        cwd=ROOT,
        env=dict(os.environ, HOME=str(home)),
        capture_output=True,
        text=True,
        timeout=300,
    )
    log = proc.stdout + proc.stderr
    assert proc.returncode == 0, log[-6000:]
    # Hardware the CI lacks (RS-485, T113) only logs handled errors; these
    # mean Klippy itself failed, e.g. a K2 module out of step with the core.
    for marker in FATAL:
        assert marker not in log, log[-6000:]
    return log
