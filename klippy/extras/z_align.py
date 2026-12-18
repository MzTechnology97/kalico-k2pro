# Copyright (C) 2026  36573259+Jacob10383@users.noreply.github.com
# This file may be distributed under the terms of the GNU GPLv3 license.
#
# MCU-assisted Z prep helper for integrated homing.
#
# Coordinates the MCU-side dual-Z photoelectric alignment before final host
# Z homing. XY homing can run while the MCU alignment is active; the post-align
# bed rise is a normal homing move.
#
# Example config with current Python defaults:
# [z_align]
# quick_speed: 30  # mm/s for the MCU-side fast drop into the switches.
# slow_speed: 10  # mm/s for the MCU-side slow settle pass.
# rising_dist: 10  # mm lift between the fast and slow MCU passes.
# safe_dist: 40  # mm max extra one-sided drop after the other switch triggers.
# filter_cnt: 10  # Consecutive switch samples required before accepting a trigger.
# timeout: 30  # Seconds allowed for a single MCU z_align attempt.
# retries: 5  # Max MCU retry attempts before aborting.
# retry_tolerance: 10  # Allowed left/right mismatch in MCU-reported steps.
# endstop_pin_z: PA15, PA8  # Bottom photoelectric switch pins, one per Z motor.
#                           # The single-Z K2 Pro uses one switch: PA15.
# zd_up: 0  # Direction level that moves Z away from the switches.
# zes_untrig: 1  # Logic level reported by an untriggered switch.
# rise_distance: 340  # mm rise after switch alignment before final Z home.
# rise_speed: 50  # mm/s for that long post-align rise.
# temp_rise_max_z_accel: 200  # Temporary accel cap for the post-align rise.
# zmax: 350  # Logical Z coordinate after MCU bottom-switch alignment.
#
import json
import logging
import math
import os

from .. import mcu
from . import k2_native
from .motor_control import MOTOR_COMMAND_TIMEOUT


def _klog(msg, *args, level=logging.info):
    level("z_align: " + msg, *args)


POLL_INTERVAL = 0.010
TEMP_RISE_MAX_Z_VELOCITY = 100.0
TEMP_RISE_MAX_Z_ACCEL = 200.0
STARTUP_RISE_PRIME_MAX_DIST = 0.1
STARTUP_RISE_PRIME_SPEED = 10.0
TILT_BIAS_FILE = os.path.join(
    '/mnt/UDISK/printer_data' if os.path.isdir('/mnt/UDISK/printer_data')
    else os.path.expanduser('~/printer_data'),
    'z_align_tilt_bias.json')
MAX_TILT_BIAS = 1.0
# Largest distance argument sent to the MCU routine. The stock K2-series
# host code never exceeds it, and larger values misbehaved on a K2 Pro.
MAX_MCU_DISTANCE_STEPS = 0xFFFF

# Kalico's own main MCU firmware (src/k2_z_align.c, from Jacob10383's
# native-mcu-beta) drops onto the switches, then backs off and re-approaches
# them MCU_PASSES times. Speeds and distances are real bed mm there.
# mm a switch that is pressed at the start may lift to release
LIFT_MAX_DIST = 8.0
FAST_MAX_MARGIN = 20.0  # mm fast drop allowed beyond the Z range
FILTER_COUNT = 10  # Consecutive switch samples, one per halfstep
MCU_PASSES = 2  # Re-approaches per alignment
SETTLE_TIME = 0.150  # s at rest after each stop, before the next move
MCU_Z_ALIGN_ERROR_REASONS = {
    1: 'invalid MCU z-align configuration',
    2: 'a bottom switch did not release after lifting',
    3: 'a bottom switch did not trigger within the Z range',
    4: 'one Z side dropped more than safe_dist after the other side stopped',
    5: 'a bottom switch did not trigger again on a re-approach',
    6: 'MCU z-align was force-stopped',
}
MCU_Z_ALIGN_PHASES = {1: 'clear', 2: 'fast', 3: 'retract', 4: 'slow'}
STOCK_QUERY_FORMAT = (
    "query_z_align oid=%c enable=%c quickSpeed=%u slowSpeed=%u"
    " risingDist=%u filterCnt=%c safeDist=%u")
STOCK_STATUS_FORMAT = "z_align_status oid=%c flag=%i deltaError1=%i"
NATIVE_QUERY_FORMAT = (
    "query_z_align oid=%c quick_ticks=%u slow_ticks=%u retract=%u"
    " safe=%u fast_max=%u lift_max=%u filter=%c settle_ticks=%u")
NATIVE_STATUS_FORMAT = (
    "z_align_status oid=%c flag=%c error=%c phase=%c start=%c end=%c"
    " lift=%u fast0=%u fast1=%u released0=%u released1=%u"
    " slow0_0=%u slow0_1=%u slow1_0=%u slow1_1=%u")


class ZAlignNullEndstop:
    def __init__(self, steppers, reactor):
        self._steppers = tuple(steppers)
        self._reactor = reactor

    def get_steppers(self):
        return list(self._steppers)

    def home_start(self, print_time, sample_time, sample_count,
                   rest_time, triggered=True):
        return self._reactor.completion()

    def home_wait(self, home_end_time):
        return 0.0

    def query_endstop(self, print_time):
        return False


class ZAlign:
    # Stock Creality firmware until _build_config sees Kalico's
    _native = False
    _toggles_per_step = 2

    def __init__(self, config):
        self.config = config
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.endstop_pin_z = config.getlist('endstop_pin_z', ('PA15', 'PA8'))
        self.zd_up = config.getint('zd_up', 0)
        self.zes_untrig = config.getint('zes_untrig', 1)
        self.fast_drop_speed = config.getfloat('quick_speed', 30.0, above=0.0)
        self.settle_drop_speed = config.getfloat('slow_speed', 10.0, above=0.0)
        self.mcu_rising_dist = config.getfloat('rising_dist', 10.0, above=0.0)
        self.mcu_filter_count = config.getint('filter_cnt', 10, minval=1)
        self.retries = config.getint('retries', 5, minval=1)
        self.retry_tolerance = config.getint('retry_tolerance', 10, minval=0)
        self.rise_distance = config.getfloat('rise_distance', 340.0, above=0.0)
        self.rise_speed = config.getfloat('rise_speed', 50.0, above=0.0)
        self.temp_rise_max_z_accel = config.getfloat(
            'temp_rise_max_z_accel', TEMP_RISE_MAX_Z_ACCEL, above=0.0)
        self.safe_dist = config.getfloat('safe_dist', 40.0, above=0.0)
        self.timeout = config.getfloat('timeout', 30.0, above=0.0)
        self.zmax = config.getfloat('zmax', 350.0, above=0.0)
        # The MCU z_align routine runs in Creality's step units:
        # rotation_distance / (full_steps_per_rotation * microsteps), without
        # gear_ratio, exactly like the stock K2-series host code. On the K2
        # Plus (no gear ratio) this equals the real step distance; the geared
        # K2 Pro stock firmware is tuned for these units.
        stepper_z_config = config.getsection('stepper_z')
        self._mcu_step_distance = (
            stepper_z_config.getfloat('rotation_distance', above=0.0)
            / (stepper_z_config.getint(
                'full_steps_per_rotation', 200, minval=1)
               * stepper_z_config.getint('microsteps', minval=1)))
        # Only with Kalico's own MCU firmware, where quick_speed and
        # slow_speed are real bed mm/s too
        self.retract_dist = config.getfloat('retract_dist', 2.0, above=0.0)
        self.repeat_tolerance = config.getfloat(
            'repeat_tolerance', 0.01, above=0.0)
        self.repeat_max = config.getfloat(
            'repeat_max', 0.5, minval=self.repeat_tolerance)
        self.fast_max_dist = (
            stepper_z_config.getfloat('position_max', 360.0, note_valid=False)
            - stepper_z_config.getfloat('position_min', 0.0, note_valid=False)
            + FAST_MAX_MARGIN)
        self._last_repeat_mm = [0.0] * len(self.endstop_pin_z)
        self._toolhead = None
        self._z_align_query_cmd = None
        self._z_align_force_stop_cmd = None
        self._main_mcu = mcu.get_printer_mcu(self.printer, "mcu")
        self._oidz = self._main_mcu.create_oid()
        self._main_mcu.register_config_callback(self._build_config)
        self._step_distance = None
        self._z_align_status = {}
        self._orig_serial_handle_default = None
        self._state = 'idle'
        self._error = None
        self._phase_deadline = None
        self._prepared_zmax = None
        self._target_z = None
        self._logical_z_applied = False
        self._settle_attempt = 0
        self._last_retry_delta_mm = 0.0
        self._last_retry_delta_steps = 0
        self._z_tilt = None
        self._tilt_bias = 0.0
        self._learn_delta = None
        self._bottom_anchor = None
        self.endstop_pin_status = [0] * min(len(self.endstop_pin_z), 8)
        self.pin_len = min(len(self.endstop_pin_z), 8)
        self._timer = self.reactor.register_timer(
            self._handle_timer, self.reactor.NEVER)
        buttons = self.printer.load_object(config, 'buttons')
        buttons.register_buttons(self.endstop_pin_z, self._button_handler)
        self.printer.register_event_handler('klippy:connect', self._handle_connect)
        self.printer.register_event_handler('klippy:ready', self._handle_ready)
        self.printer.register_event_handler(
            'klippy:shutdown', self._handle_shutdown)
        self.printer.register_event_handler(
            'stepper_enable:motor_off', self._handle_motor_off)
        self.printer.register_event_handler(
            'gcode:request_restart', self._handle_request_restart)

    def _build_config(self):
        self._native = k2_native.is_native(self._main_mcu)
        _klog('main MCU runs %s firmware',
              'Kalico' if self._native else 'stock Creality')
        config_z_align = "config_z_align oid=%d" % (self._oidz,)
        self._main_mcu.add_config_cmd(config_z_align)
        for stepper_index, endstop_pin in enumerate(self.endstop_pin_z):
            section_name = 'stepper_z' if stepper_index == 0 else 'stepper_z%d' % (stepper_index,)
            section = self.config.getsection(section_name)
            step_pin = section.get('step_pin')
            dir_pin = section.get('dir_pin')
            zd_up = self.zd_up
            if self._native:
                # Kalico's routine: away from the switches is toward Z min,
                # the DIR level equal to the pin's inversion
                zd_up = 1 if dir_pin.startswith('!') else 0
            if dir_pin.startswith('!'):
                dir_pin = dir_pin[1:]
            config_z_align_add = (
                "config_z_align_add oid=%d z_indx=%d zs_pin=%s zd_pin=%s "
                "zd_up=%d zes_pin=%s zes_untrig=%d"
                % (
                    self._oidz,
                    stepper_index,
                    step_pin,
                    dir_pin,
                    zd_up,
                    endstop_pin,
                    self.zes_untrig,
                ))
            self._main_mcu.add_config_cmd(config_z_align_add)
            _klog(
                "config_z_align_add oid=%d z_indx=%d zs_pin=%s "
                "zd_pin=%s zd_up=%d zes_pin=%s zes_untrig=%d",
                self._oidz, stepper_index, step_pin, dir_pin, zd_up,
                endstop_pin, self.zes_untrig)

    def get_switch_states(self, state):
        return [1 if (state & (1 << i)) == 0 else 0 for i in range(self.pin_len)]

    def _button_handler(self, _eventtime, state):
        self.endstop_pin_status = self.get_switch_states(state)

    def _handle_connect(self):
        self._toolhead = self.printer.lookup_object('toolhead')
        self._install_status_cache_hook()
        if self._native:
            self._z_align_query_cmd = self._main_mcu.lookup_query_command(
                NATIVE_QUERY_FORMAT, NATIVE_STATUS_FORMAT, oid=self._oidz)
        else:
            self._z_align_query_cmd = self._main_mcu.lookup_query_command(
                STOCK_QUERY_FORMAT, STOCK_STATUS_FORMAT, oid=self._oidz)
        self._z_align_force_stop_cmd = self._main_mcu.lookup_command(
            "z_align_force_stop oid=%c", cq=None)
        steppers = {
            stepper.get_name(): stepper
            for stepper in self._toolhead.get_kinematics().get_steppers()
        }
        stepper_z = steppers.get('stepper_z')
        if stepper_z is None:
            raise self.printer.config_error(
                'z_align requires the stepper_z object')
        self._step_distance = stepper_z.get_step_dist()
        if self._native:
            self._setup_native()
        self._reset_runtime()

    def _setup_native(self):
        z_steppers = self._z_steppers()
        if len(z_steppers) != len(self.endstop_pin_z):
            raise self.printer.config_error(
                'z_align endstop_pin_z count (%d) must match Z stepper '
                'count (%d)' % (len(self.endstop_pin_z), len(z_steppers)))
        # The MCU routine toggles each step pin itself: a driver that steps
        # on both edges moves one step per toggle, otherwise two toggles
        modes = {stepper.get_name(): bool(stepper.get_pulse_duration()[1])
                 for stepper in z_steppers}
        if len(set(modes.values())) > 1:
            raise self.printer.config_error(
                'z_align needs every Z stepper in the same step mode: %s'
                % (modes,))
        self._toggles_per_step = 1 if all(modes.values()) else 2
        # The most an alignment lifts the bed above the switches
        self.mcu_rising_dist = max(LIFT_MAX_DIST, self.retract_dist)
        slow_dist = LIFT_MAX_DIST + self.retract_dist * (1 + 3 * MCU_PASSES)
        settles = 2 + 2 * MCU_PASSES
        self.timeout = 1.5 * (
            self.fast_max_dist / self.fast_drop_speed
            + slow_dist / self.settle_drop_speed
            + settles * SETTLE_TIME) + 5.0
        _klog('Kalico z-align: Z steps on %s, fast %.1f mm/s, slow %.1f mm/s,'
              ' retract %.2f mm, timeout %.0f s',
              'both edges' if self._toggles_per_step == 1 else 'one edge',
              self.fast_drop_speed, self.settle_drop_speed,
              self.retract_dist, self.timeout)

    def _handle_ready(self):
        try:
            self._install_tilt_learning()
        except Exception:
            self._z_tilt = None
            _klog('learned Z-tilt setup failed; continuing without it',
                  level=logging.exception)

    def _install_tilt_learning(self):
        self._load_tilt_bias()
        z_tilt = self.printer.lookup_object('z_tilt', None)
        if z_tilt is None or len(z_tilt.z_helper.z_steppers) != 2:
            return
        original_finalize = z_tilt.probe_helper.finalize_callback
        original_adjust = z_tilt.z_helper.adjust_steppers

        def finalize(offsets, positions):
            try:
                result = original_finalize(offsets, positions)
            except Exception:
                self._learn_delta = None
                raise
            if self._learn_delta is not None and z_tilt.z_status.applied:
                learned = self._tilt_bias + self._learn_delta
                self._learn_delta = None
                self._save_tilt_bias(learned)
            return result

        def adjust(adjustments, speed):
            result = original_adjust(adjustments, speed)
            if self._learn_delta is not None:
                try:
                    self._learn_delta += (
                        float(adjustments[1]) - float(adjustments[0]))
                except Exception:
                    self._learn_delta = None
                    _klog('discarding invalid Z-tilt learning data',
                          level=logging.exception)
            return result

        z_tilt.probe_helper.finalize_callback = finalize
        z_tilt.z_helper.adjust_steppers = adjust
        self._z_tilt = z_tilt

    def _handle_motor_off(self, *_args):
        # older cores passed print_time, motion_queuing cores send nothing
        self._learn_delta = None
        self._bottom_anchor = None

    def _load_tilt_bias(self):
        self._tilt_bias = 0.0
        try:
            with open(TILT_BIAS_FILE) as stream:
                value = float(json.load(stream)['bias_mm'])
            if not math.isfinite(value) or abs(value) > MAX_TILT_BIAS:
                raise ValueError('bias outside +/-%.1fmm' % MAX_TILT_BIAS)
            self._tilt_bias = value
        except FileNotFoundError:
            pass
        except Exception:
            _klog('ignoring invalid tilt-bias file %s', TILT_BIAS_FILE,
                  level=logging.exception)

    def _save_tilt_bias(self, value):
        try:
            value = round(float(value), 6)
            if not math.isfinite(value) or abs(value) > MAX_TILT_BIAS:
                raise ValueError('learned bias outside +/-%.1fmm' % MAX_TILT_BIAS)
            os.makedirs(os.path.dirname(TILT_BIAS_FILE), exist_ok=True)
            temp = TILT_BIAS_FILE + '.tmp'
            with open(temp, 'w') as stream:
                json.dump({'version': 1, 'bias_mm': value}, stream)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp, TILT_BIAS_FILE)
            self._tilt_bias = value
            _klog('learned Z-tilt bias %.6fmm', value)
        except Exception:
            _klog('unable to save learned Z-tilt bias',
                  level=logging.exception)

    def _apply_tilt_bias(self):
        if self._z_tilt is None:
            return False
        if self._tilt_bias:
            self._z_tilt.z_helper.adjust_steppers(
                [0.0, self._tilt_bias], self.settle_drop_speed)
            self._toolhead.wait_moves()
        self._learn_delta = 0.0
        return bool(self._tilt_bias)

    def _handle_z_align_status(self, params, source="callback"):
        self._z_align_status = dict(params)

    def _install_status_cache_hook(self):
        serial = self._main_mcu._serial
        if self._orig_serial_handle_default is not None:
            return
        self._orig_serial_handle_default = serial.handle_default

        def wrapped_handle_default(params):
            if isinstance(params, dict) and params.get("#name") == "z_align_status":
                self._handle_z_align_status(params, source="default")
                return
            return self._orig_serial_handle_default(params)

        serial.handle_default = wrapped_handle_default
        _klog("installed serial default hook for z_align_status")

    def _handle_request_restart(self, _print_time):
        self._learn_delta = None
        self._bottom_anchor = None
        self._reset_runtime()

    def _handle_shutdown(self):
        self.reactor.update_timer(self._timer, self.reactor.NEVER)
        self._reset_runtime()

    def _reset_runtime(self):
        self._state = 'idle'
        self._error = None
        self._phase_deadline = None
        self._prepared_zmax = None
        self._target_z = None
        self._logical_z_applied = False
        self._settle_attempt = 0
        self._last_retry_delta_mm = 0.0
        self._last_retry_delta_steps = 0
        self._z_align_status = {}

    def _say(self, msg):
        _klog('%s', msg)
        try:
            self.gcode.respond_info('Z prep: %s' % (msg,))
        except Exception:
            _klog(
                'failed to echo console message',
                level=logging.exception)

    def _request_homing_abort(self, reason):
        homing = self.printer.lookup_object('homing')
        if not homing.has_active_homing_session():
            return
        homing.request_homing_abort(
            reason=reason,
            detail={'source': 'z_align'},
            abort_z_align=False)

    def _ensure_ready(self):
        if self._toolhead is None:
            raise self.printer.command_error('Z_ALIGN is not connected')
        if self._z_align_query_cmd is None or self._z_align_force_stop_cmd is None:
            raise self.printer.command_error('Z_ALIGN MCU path is not connected')

    def _is_toolhead_z_homed(self):
        if self._toolhead is None:
            return False
        try:
            eventtime = self.reactor.monotonic()
            homed_axes = self._toolhead.get_kinematics().get_status(
                eventtime).get('homed_axes', '')
        except Exception:
            _klog(
                'failed reading toolhead Z homed state',
                level=logging.exception)
            return False
        return 'z' in homed_axes

    def _homing_session_aborted(self):
        homing = self.printer.lookup_object('homing')
        return bool(homing.is_homing_session_aborted())

    def _get_homing_abort_reason(self):
        homing = self.printer.lookup_object('homing')
        return homing.motor_fault_abort_reason

    def _z_protection_active(self):
        motor_control = self.printer.lookup_object('motor_control')
        try:
            result = motor_control.query_kinematic_protection_status(
                data=11, timeout=MOTOR_COMMAND_TIMEOUT)
        except Exception as err:
            _klog(
                'failed querying Z protection before logical Z apply',
                level=logging.exception)
            raise self.printer.command_error(
                'Z prep could not verify Z motor protection state: %s'
                % (err,))
        return any(bool(result.get(axis, {}).get('has_error'))
                   for axis in ('z', 'z1'))

    def _calc_speed_ticks(self, speed):
        mcu_freq = self._main_mcu._serial.msgparser.get_constant_float('CLOCK_FREQ')
        if self._native:
            # Ticks between step-pin toggles, in real bed mm
            return max(1, int((self._step_distance / speed) * mcu_freq
                              / self._toggles_per_step))
        return max(1, int((self._mcu_step_distance / speed) * mcu_freq / 2.0))

    def _calc_time_ticks(self, seconds):
        mcu_freq = self._main_mcu._serial.msgparser.get_constant_float('CLOCK_FREQ')
        return max(1, int(seconds * mcu_freq))

    def _calc_distance_steps(self, distance):
        if self._native:
            # Step-pin toggles for a real distance
            return max(1, int(distance / self._step_distance)
                       * self._toggles_per_step)
        steps = max(1, int(distance / self._mcu_step_distance) * 2)
        if steps > MAX_MCU_DISTANCE_STEPS:
            _klog('clamping %.1fmm (%d MCU steps) to %d MCU steps',
                  distance, steps, MAX_MCU_DISTANCE_STEPS,
                  level=logging.warning)
            steps = MAX_MCU_DISTANCE_STEPS
        return steps

    def _enable_z_align_steppers(self):
        # Returns the reactor time at which the enable pins take effect.
        stepper_enable = self.printer.lookup_object('stepper_enable', None)
        if stepper_enable is None or not hasattr(stepper_enable, 'set_motors_enable'):
            raise self.printer.command_error(
                'Z_ALIGN requires stepper_enable.set_motors_enable')
        did_enable = False
        for stepper_index in range(len(self.endstop_pin_z)):
            stepper_name = 'stepper_z' if stepper_index == 0 else 'stepper_z%d' % (
                stepper_index,)
            try:
                if stepper_enable.set_motors_enable([stepper_name], True):
                    did_enable = True
            except Exception as err:
                raise self.printer.command_error(
                    'Z_ALIGN failed enabling %s before MCU z_align: %s'
                    % (stepper_name, err))
        now = self.reactor.monotonic()
        if not did_enable:
            return now
        # set_motors_enable() schedules the enable on the toolhead timeline
        # (about BUFFER_TIME_START ahead when idle) while the MCU z_align
        # command runs at once: start it only when the motors are enabled
        # (same approach as Jacob10383/kalico z_align).
        enable_time = self._toolhead.get_last_move_time()
        lead = enable_time - self._main_mcu.estimated_print_time(now)
        return now + max(0., lead)

    def _force_stop_mcu_z_align(self):
        if self._z_align_force_stop_cmd is None:
            return
        try:
            self._z_align_force_stop_cmd.send([self._oidz])
        except Exception:
            _klog(
                'failed to force stop MCU z_align',
                level=logging.exception)

    def _consume_startup_rise_prime(self):
        homing = self.printer.lookup_object('homing')
        # Works around the stock firmware's first Z move after a restart;
        # Kalico's firmware tracks the DIR level itself
        return (bool(homing.consume_z_align_rise_startup_prime())
                and not self._native)

    def _start_mcu_z_align_attempt(self):
        if self._native:
            return self._start_native_attempt()
        quick_ticks = self._calc_speed_ticks(self.fast_drop_speed)
        slow_ticks = self._calc_speed_ticks(self.settle_drop_speed)
        rising_steps = self._calc_distance_steps(self.mcu_rising_dist)
        safe_steps = self._calc_distance_steps(self.safe_dist)
        if not self._settle_attempt:
            self._settle_attempt = 1
        self._z_align_status = {}
        self._z_align_query_cmd.send([
            self._oidz, 1, quick_ticks, slow_ticks,
            rising_steps, self.mcu_filter_count, safe_steps])
        self._phase_deadline = self.reactor.monotonic() + self.timeout
        self._state = 'mcu_wait'

    def _poll_mcu_z_align(self, eventtime):
        if self._phase_deadline is not None and eventtime > self._phase_deadline:
            _klog("timeout waiting status=%s", self._z_align_status)
            self._force_stop_mcu_z_align()
            self._fail(
                'timed out waiting for MCU z_align',
                request_homing_abort=True)
            return self.reactor.NEVER
        status = self._z_align_status
        flag = int(status.get('flag', 0) or 0)
        if flag == 0:
            return eventtime + POLL_INTERVAL
        if self._native:
            return self._finish_native_attempt(status)
        _klog('MCU z-align attempt %d/%d status=%s',
              self._settle_attempt, self.retries, status)
        if flag == 2:
            self._force_stop_mcu_z_align()
            if self._settle_attempt >= self.retries:
                self._fail(
                    'MCU z_align reported photoelectric error'
                    ' after %d/%d attempts'
                    % (self._settle_attempt, self.retries),
                    request_homing_abort=True)
                return self.reactor.NEVER
            self._say(
                'mcu z_align reported photoelectric error; retrying attempt %d/%d'
                % (self._settle_attempt + 1, self.retries))
            self._settle_attempt += 1
            self._phase_deadline = None
            self._state = 'mcu_start'
            return self.reactor.NOW
        delta_steps = int(status.get('deltaError1', 0) or 0)
        delta_mm = delta_steps * (self._step_distance or 0.0)
        self._last_retry_delta_steps = delta_steps
        self._last_retry_delta_mm = delta_mm
        tolerance_mm = self.retry_tolerance * (self._step_distance or 0.0)
        if abs(delta_steps) <= self.retry_tolerance:
            self._say(
                'MCU z-align attempt %d/%d: delta %.4fmm'
                % (self._settle_attempt, self.retries, delta_mm))
            self._phase_deadline = None
            self._prepared_zmax = self.zmax
            self._target_z = max(0.0, self._prepared_zmax - self.rise_distance)
            self._state = 'prepared'
            return self.reactor.NEVER
        if self._settle_attempt >= self.retries:
            self._fail(
                'MCU z-align delta %.4fmm exceeded tolerance %.4fmm'
                ' after %d/%d attempts'
                % (delta_mm, tolerance_mm, self._settle_attempt, self.retries),
                request_homing_abort=True)
            return self.reactor.NEVER
        self._settle_attempt += 1
        self._say(
            'MCU z-align attempt %d/%d: delta %.4fmm exceeds tolerance %.4fmm;'
            ' retrying attempt %d/%d'
            % (self._settle_attempt - 1, self.retries,
               delta_mm, tolerance_mm, self._settle_attempt, self.retries))
        self._state = 'mcu_start'
        return self.reactor.NOW

    # -- Kalico's own MCU firmware ------------------------------------------
    # From Jacob10383/kalico native-mcu-beta (z_align.py, 2026-12-03).
    # retries counts the attempts, like the stock path.

    @staticmethod
    def _switch_text(bits):
        names = [name for i, name in enumerate(('Z', 'Z1')) if bits & (1 << i)]
        return '+'.join(names) + ' pressed' if names else 'none pressed'

    def _start_native_attempt(self):
        if not self._settle_attempt:
            self._settle_attempt = 1
        self._z_align_status = {}
        self._attempt_started = self.reactor.monotonic()
        params = self._z_align_query_cmd.send([
            self._oidz,
            self._calc_speed_ticks(self.fast_drop_speed),
            self._calc_speed_ticks(self.settle_drop_speed),
            self._calc_distance_steps(self.retract_dist),
            self._calc_distance_steps(self.safe_dist),
            self._calc_distance_steps(self.fast_max_dist),
            self._calc_distance_steps(LIFT_MAX_DIST),
            FILTER_COUNT,
            self._calc_time_ticks(SETTLE_TIME)])
        if self._state != 'mcu_start':
            # Aborted or shut down while the start query was in flight
            self._force_stop_mcu_z_align()
            return
        start = int((params or {}).get('start', 0) or 0)
        _klog('MCU z-align attempt %d/%d start: %s, %s',
              self._settle_attempt, self.retries, self._switch_text(start),
              'lifting to release first' if start else 'dropping first')
        # A rejected start is answered with its final status
        if params and int(params.get('flag', 0) or 0):
            self._z_align_status = dict(params)
        self._phase_deadline = self.reactor.monotonic() + self.timeout
        self._state = 'mcu_wait'

    def _alignment_result(self, status):
        """Corrected tilt and each side's miss on the two re-approaches."""
        step = self._step_distance or 0.0
        expected = (self._calc_distance_steps(self.retract_dist)
                    // self._toggles_per_step)
        sides = len(self.endstop_pin_z)

        def steps(key):
            return int(status.get(key, 0) or 0)

        tilt = (steps('fast0') - steps('fast1')) * step if sides > 1 else 0.0
        misses = [
            [abs(steps('slow%d_%d' % (p, side)) - expected) * step
             for side in range(sides)]
            for p in range(MCU_PASSES)]
        return tilt, misses

    def _native_trace(self, status):
        step = self._step_distance or 0.0
        toggle_mm = step / float(self._toggles_per_step)
        sides = ('Z', 'Z1')[:len(self.endstop_pin_z)]

        def steps(key):
            return int(status.get(key, 0) or 0)

        ok = steps('flag') == 1
        phase = steps('phase')
        if ok:
            outcome = 'ok'
        else:
            outcome = 'failed: %s' % (MCU_Z_ALIGN_ERROR_REASONS.get(
                steps('error'), 'error %d' % (steps('error'),)),)
        elapsed = self.reactor.monotonic() - getattr(
            self, '_attempt_started', self.reactor.monotonic())
        parts = ['%s in %.1fs, phase %s' % (
                     outcome, elapsed, MCU_Z_ALIGN_PHASES.get(phase, 'start')),
                 'start %s, end %s' % (self._switch_text(steps('start')),
                                       self._switch_text(steps('end')))]
        if steps('start') and (ok or phase > 1):
            parts.append('release lift %.4fmm' % (steps('lift') * toggle_mm,))
        if ok or phase >= 2:
            parts.append('fast drop ' + ' / '.join(
                '%s %.4f' % (name, steps('fast%d' % i) * step)
                for i, name in enumerate(sides)) + ' mm')
        if ok or phase >= 4:
            parts.append('retract release ' + ' / '.join(
                '%s %.4f' % (name, steps('released%d' % i) * toggle_mm)
                for i, name in enumerate(sides)) + ' mm')
        if ok:
            _tilt, misses = self._alignment_result(status)
            parts.append('re-approach miss ' + ' / '.join(
                '%s %.4f,%.4f' % (name, misses[0][i], misses[1][i])
                for i, name in enumerate(sides)) + ' mm')
        return '; '.join(parts)

    def _finish_native_attempt(self, status):
        _klog('MCU z-align attempt %d/%d: %s', self._settle_attempt,
              self.retries, self._native_trace(status))
        if int(status.get('flag', 0) or 0) != 1:
            # Mechanical or safety failures; a retry would repeat them
            reason = MCU_Z_ALIGN_ERROR_REASONS.get(
                int(status.get('error', 0) or 0),
                'MCU z-align reported an error')
            self._force_stop_mcu_z_align()
            self._fail('MCU z-align: %s' % (reason,),
                       request_homing_abort=True)
            return self.reactor.NEVER
        tilt, misses = self._alignment_result(status)
        repeat = misses[-1]
        worst = max(repeat)
        self._last_retry_delta_mm = tilt
        self._last_retry_delta_steps = int(round(
            tilt / self._step_distance)) if self._step_distance else 0
        self._last_repeat_mm = list(repeat)
        if worst > self.repeat_tolerance and self._settle_attempt < self.retries:
            self._settle_attempt += 1
            self._say(
                'alignment repeatability %.4fmm is over %.4fmm;'
                ' retrying (attempt %d/%d)'
                % (worst, self.repeat_tolerance, self._settle_attempt,
                   self.retries))
            self._phase_deadline = None
            self._state = 'mcu_start'
            return self.reactor.NOW
        if worst > self.repeat_max:
            self._fail(
                'MCU z-align repeatability %.4fmm is over repeat_max %.4fmm'
                ' after %d attempts'
                % (worst, self.repeat_max, self._settle_attempt),
                request_homing_abort=True)
            return self.reactor.NEVER
        if len(repeat) > 1:
            msg = ('tilt corrected %.2fmm, repeatability Z %.4f / Z1 %.4f mm'
                   % (abs(tilt), repeat[0], repeat[1]))
        else:
            msg = 'repeatability Z %.4f mm' % (repeat[0],)
        if worst > self.repeat_tolerance:
            msg += ('; over %.4fmm after %d attempts, so a power-loss'
                    ' resume may be less accurate'
                    % (self.repeat_tolerance, self._settle_attempt))
        self._say(msg)
        self._phase_deadline = None
        self._prepared_zmax = self.zmax
        self._target_z = max(0.0, self._prepared_zmax - self.rise_distance)
        self._state = 'prepared'
        return self.reactor.NEVER

    def _get_z_home_endstops(self):
        kin = self._toolhead.get_kinematics()
        rails = getattr(kin, 'rails', None)
        if rails is None or len(rails) < 3:
            raise self.printer.command_error(
                'Z prep requires Z rail endstops for safety-monitored rise')
        return rails[2].get_endstops()

    def _get_z_limit_snapshot(self):
        kin = self._toolhead.get_kinematics()
        if (not hasattr(kin, 'max_z_velocity')
                or not hasattr(kin, 'max_z_accel')):
            raise self.printer.command_error(
                'Z prep requires kinematics support for max_z_velocity/max_z_accel')
        return {
            'max_z_velocity': kin.max_z_velocity,
            'max_z_accel': kin.max_z_accel,
        }

    def _apply_temp_z_limits(self):
        kin = self._toolhead.get_kinematics()
        snapshot = self._get_z_limit_snapshot()
        kin.max_z_velocity = TEMP_RISE_MAX_Z_VELOCITY
        kin.max_z_accel = self.temp_rise_max_z_accel
        return snapshot

    def _restore_z_limits(self, snapshot):
        if snapshot is None:
            return
        kin = self._toolhead.get_kinematics()
        kin.max_z_velocity = snapshot['max_z_velocity']
        kin.max_z_accel = snapshot['max_z_accel']

    def _fail(self, msg, request_homing_abort=False):
        self._say(msg)
        self._error = msg
        self._state = 'error'
        self.invalidate_homing_state()
        if request_homing_abort:
            self._request_homing_abort(msg)

    def _handle_timer(self, eventtime):
        try:
            while True:
                if self._state == 'mcu_start':
                    self._start_mcu_z_align_attempt()
                    continue
                if self._state == 'mcu_wait':
                    return self._poll_mcu_z_align(eventtime)
                return self.reactor.NEVER
        except Exception:
            _klog('crashed', level=logging.exception)
            self._fail(
                'crashed; check klippy.log',
                request_homing_abort=True)
            return self.reactor.NEVER

    def is_active(self):
        return self._state in ('mcu_start', 'mcu_wait', 'prepared', 'blocking_rise')

    def needs_prep(self):
        return not self._is_toolhead_z_homed()

    def start_prepare(self):
        self._ensure_ready()
        if self._is_toolhead_z_homed():
            return False
        if self._state not in ('idle', 'error'):
            raise self.printer.command_error('Z prep is already running')
        self._learn_delta = None
        self._bottom_anchor = None
        self._reset_runtime()
        start_time = self._enable_z_align_steppers()
        self._state = 'mcu_start'
        self.reactor.update_timer(self._timer, start_time)
        return True

    def wait_prepare_complete(self):
        if self._is_toolhead_z_homed():
            return {
                'skipped': True,
                'z_known': self._is_toolhead_z_homed(),
            }
        self._ensure_ready()
        while True:
            if self._state == 'prepared':
                return {
                    'prepared_zmax': self._prepared_zmax,
                    'target_z': self._target_z,
                    'delta_steps': self._last_retry_delta_steps,
                    'delta_mm': self._last_retry_delta_mm,
                    'skipped': False,
                    'z_known': self._is_toolhead_z_homed(),
                }
            if self._state == 'error':
                raise self.printer.command_error(
                    self._error or 'Z prep failed')
            if self._state == 'idle':
                raise self.printer.command_error(
                    'Z prep was not started before wait_prepare_complete')
            eventtime = self.reactor.monotonic()
            self.reactor.pause(eventtime + 0.100)

    def _z_steppers(self):
        return list(self._toolhead.get_kinematics().rails[2].get_steppers())

    def validate_reference_frame(self, frame):
        try:
            values = [float(value) for value in frame]
            steppers = self._z_steppers()
            z_min, z_max = self._toolhead.get_kinematics().rails[2].get_range()
            # One position per Z stepper: K2 Plus dual Z or single-Z K2 Pro.
            if len(values) != len(steppers) or len(values) not in (1, 2):
                raise ValueError('expected one Z position per Z stepper')
            if not all(math.isfinite(value) for value in values):
                raise ValueError('non-finite Z position')
            if min(values) < z_min or max(values) > z_max:
                raise ValueError('Z position outside configured range')
            if max(values) - min(values) > (
                    MAX_TILT_BIAS + max(s.get_step_dist() for s in steppers)):
                raise ValueError('Z differential exceeds limit')
            return values
        except Exception as err:
            raise self.printer.command_error(
                'Invalid Z reference frame: %s' % err)

    def _record_bottom_anchor(self):
        try:
            self._bottom_anchor = [
                stepper.get_mcu_position() for stepper in self._z_steppers()]
        except Exception:
            self._bottom_anchor = None
            _klog('unable to capture PLR Z anchor', level=logging.exception)

    def capture_reference_frame(self):
        if self._bottom_anchor is None or not self._logical_z_applied:
            return None
        try:
            return self.validate_reference_frame([
                stepper.mcu_to_commanded_position(anchor)
                for stepper, anchor in zip(
                    self._z_steppers(), self._bottom_anchor)
            ])
        except Exception:
            return None

    def _apply_reference_frame(self, frame):
        values = self.validate_reference_frame(frame)
        common = max(values)
        adjustments = [common - value for value in values]
        adjusted = max(adjustments) > 1.0e-9
        if adjusted:
            if self._z_tilt is None:
                raise self.printer.command_error(
                    'Z reference restore requires z_tilt')
            self._z_tilt.z_helper.adjust_steppers(
                adjustments, self.settle_drop_speed)
            self._toolhead.wait_moves()
        restored = self.capture_reference_frame()
        if restored is None or any(
                abs(actual - expected) > stepper.get_step_dist() * 1.5
                for actual, expected, stepper in zip(
                    restored, values, self._z_steppers())):
            raise self.printer.command_error('Z reference restore did not verify')
        return adjusted

    def perform_blocking_rise(
            self, monitored=True, target_z=None, rise_speed=None,
            reference_frame=None):
        if self._is_toolhead_z_homed():
            return False
        self._ensure_ready()
        if self._state != 'prepared':
            self.wait_prepare_complete()
        if self._homing_session_aborted():
            self.invalidate_homing_state()
            raise self.printer.command_error(
                'Z prep refusing blocking rise after an aborted homing session')
        if monitored and self._z_protection_active():
            self.invalidate_homing_state()
            raise self.printer.command_error(
                'Z prep refusing blocking rise while a Z protection fault is active')
        zmax = self._prepared_zmax if self._prepared_zmax is not None else self.zmax
        frame = (
            self.validate_reference_frame(reference_frame)
            if reference_frame is not None else None)
        reference_z = max(frame) if frame is not None else zmax
        default_target = self._target_z if self._target_z is not None else max(
            0.0, zmax - self.rise_distance)
        target_z = default_target if target_z is None else float(target_z)
        move_speed = self.rise_speed if rise_speed is None else float(rise_speed)
        z_min, z_limit = self._toolhead.get_kinematics().rails[2].get_range()
        margin = (
            max(frame) - min(frame) if frame is not None
            else abs(self._tilt_bias) if self._z_tilt is not None else 0.0)
        if (not math.isfinite(target_z) or not math.isfinite(move_speed)
                or move_speed <= 0.0
                or target_z < z_min
                or target_z > min(zmax, z_limit - margin)):
            raise self.printer.command_error('Invalid targeted Z rise')
        run_startup_prime = self._consume_startup_rise_prime()
        z_limit_snapshot = None
        try:
            self._state = 'blocking_rise'
            self._toolhead.get_last_move_time()
            z_limit_snapshot = self._apply_temp_z_limits()
            from .homing import HomingMove
            if monitored:
                endstops = self._get_z_home_endstops()
            else:
                kin = self._toolhead.get_kinematics()
                z_steppers = [s for s in kin.get_steppers() if 'z' in s.get_name()]
                endstops = [(ZAlignNullEndstop(z_steppers, self.reactor),
                             'z_rise')]
            pos = list(self._toolhead.get_position())
            self._logical_z_applied = True
            self._target_z = target_z
            if run_startup_prime:
                prime_dist = min(
                    STARTUP_RISE_PRIME_MAX_DIST,
                    max(0.1, self.mcu_rising_dist * 0.5))
                prime_start = list(pos)
                prime_start[2] = reference_z - prime_dist
                self._toolhead.set_position(prime_start, homing_axes="z")
                prime_target = list(prime_start)
                prime_target[2] = reference_z
                _klog(
                    'priming first %s Z move after restart dist=%.3f speed=%.3f',
                    'normal' if monitored else 'unmonitored',
                    prime_dist, STARTUP_RISE_PRIME_SPEED)
                prime_hmove = HomingMove(
                    self.printer, endstops, self._toolhead)
                prime_hmove.homing_move(
                    prime_target, STARTUP_RISE_PRIME_SPEED,
                    triggered=monitored, check_triggered=False)
            pos[2] = reference_z
            self._toolhead.set_position(pos, homing_axes="z")
            self._record_bottom_anchor()
            target = list(pos)
            target[2] = target_z
            hmove = HomingMove(self.printer, endstops, self._toolhead)
            hmove.homing_move(
                target, move_speed, triggered=monitored, check_triggered=False)
            if monitored and getattr(hmove, 'triggered_endstops', ()):
                raise self.printer.command_error(
                    'Z prep safety stop: Z endstop triggered during fast rise (%s)'
                    % (','.join(hmove.triggered_endstops),))
            if self._homing_session_aborted():
                raise self.printer.command_error(
                    self._get_homing_abort_reason()
                    or 'Z prep blocking rise aborted with the homing session')
            if monitored and self._z_protection_active():
                raise self.printer.command_error(
                    'Z prep refusing to finish the blocking rise while'
                    ' Z protection fault is active')
            if frame is None:
                adjusted = self._apply_tilt_bias()
            else:
                adjusted = self._apply_reference_frame(frame)
            if adjusted and self._homing_session_aborted():
                raise self.printer.command_error(
                    self._get_homing_abort_reason()
                    or 'Z prep blocking rise aborted with the homing session')
            if adjusted and monitored and self._z_protection_active():
                raise self.printer.command_error(
                    'Z prep refusing to finish after Z reference adjustment')
            self._state = 'idle'
            return True
        except Exception:
            self.invalidate_homing_state()
            raise
        finally:
            try:
                self._restore_z_limits(z_limit_snapshot)
            except Exception:
                _klog(
                    'failed to restore Z rise limits',
                    level=logging.exception)

    def perform_unmonitored_rise(self):
        """Rise through the null-endstop reference-frame path."""
        return self.perform_blocking_rise(monitored=False)

    def invalidate_homing_state(self):
        self._logical_z_applied = False
        self._prepared_zmax = None
        self._target_z = None
        self._learn_delta = None
        self._bottom_anchor = None

    def abort_internal(self, reason='Z prep aborted', motor_off=False):
        if self._state in ('idle', 'error'):
            return False
        self._force_stop_mcu_z_align()
        self._fail(reason, request_homing_abort=False)
        if motor_off:
            try:
                self.printer.lookup_object('stepper_enable').motor_off()
            except Exception:
                _klog(
                    'failed to motor_off during abort',
                    level=logging.exception)
        return True

    def get_status(self, _eventtime):
        return {
            'endstop_pin_status': list(self.endstop_pin_status),
            'state': self._state,
            'target_z': self._target_z,
            'prepared_zmax': self._prepared_zmax,
            'z_known': self._is_toolhead_z_homed(),
            'logical_z_applied': self._logical_z_applied,
            'last_retry_delta_steps': self._last_retry_delta_steps,
            'last_retry_delta_mm': self._last_retry_delta_mm,
            'firmware': 'kalico' if self._native else 'creality',
            'last_repeat_mm': list(self._last_repeat_mm),
            'error': self._error or '',
        }


def load_config(config):
    return ZAlign(config)
