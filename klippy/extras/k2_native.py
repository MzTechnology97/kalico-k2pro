# K2 main and nozzle boards: stock Creality firmware or Kalico's own build
#
# Copyright (C) 2026  MzTechnology97
#
# This file may be distributed under the terms of the GNU GPLv3 license.

# Declared only by Kalico built for the K2 boards (src/stepper.c with
# CONFIG_WANT_K2_MCU); the stock Creality firmware has no such constant.
NATIVE_CONSTANT = "K2_MOTOR_LATCH_OPTIONAL_OID"


def is_native(mcu):
    """True when the MCU runs Kalico (config/k2/firmware), False for the
    stock Creality firmware. Valid once the MCU is identified."""
    return NATIVE_CONSTANT in mcu.get_constants()
