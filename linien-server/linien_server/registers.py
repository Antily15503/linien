# This file is part of Linien and based on redpid.
#
# Copyright (C) 2016-2024 Linien Authors (https://github.com/linien-org/linien#license)
#
# Linien is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Linien is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Linien.  If not, see <http://www.gnu.org/licenses/>.

from typing import Optional

import numpy as np
import rpyc
from linien_common.common import FilterType, MHz, convert_channel_mixing_value
from linien_common.config import ACQUISITION_PORT, DEFAULT_SWEEP_SPEED
from linien_server.parameters import Parameters

from . import csrmap
from .iir_coeffs import make_filter


class Registers:
    """
    This class provides low-level access to the FPGA registers.

    High-level applications should not access this class directly but instead
    communicate by manipulating `Parameters` / `RemoteParameters`.
    """

    def __init__(
        self,
        control,
        parameters: Parameters,
        host: Optional[str] = None,
    ) -> None:
        self.control = control
        self.parameters = parameters
        self._armed_sequence = 0
        # on upload, reset all armed signals
        # TODO:
        # list that maintains the most recently written sequence to each index.
        # each entry corresponds to the type of instruction, from which parameter length can e inferred.
        # this should allow the calculation of start and end indexes, allowing for wiping.
        self._sequence_length = [[], [], [], []]

        if host is None:
            # AcquisitionService is imported only on the Red Pitaya since pyrp3 is not
            # available on Windows
            from linien_server.acquisition import AcquisitionService

            self.acquisition = AcquisitionService()
        else:
            # AcquisitionService has to be started manually on the Red Pitaya
            self.acquisition = rpyc.connect(host, ACQUISITION_PORT).root

        self._last_sweep_speed = None
        self._last_raw_acquisition_settings = None
        self._iir_cache: dict[str, tuple[list[float], list[float]]] = {}

        self.parameters.lock.add_callback(self.acquisition.exposed_set_lock_status)
        self.parameters.fetch_additional_signals.add_callback(
            self.acquisition.exposed_set_fetch_additional_signals, call_immediately=True
        )

        # sequences submitted while the PID is off; written when lock turns on
        self._pending_sequences: dict[int, list] = {}
        self.parameters.lock.add_callback(self._flush_pending_sequences)

        self.parameters.dual_channel.add_callback(
            self.acquisition.exposed_set_dual_channel, call_immediately=True
        )
        self.set("logic_sequence_arm", 0b0000)
        # and send reset signal
        self.set("logic_sequence_reset_seq", 0)
        self.set("logic_sequence_reset_seq", 1)
        self.set("logic_sequence_reset_seq", 0)

    # method used to write to the AWG; expects a 1024 long sequence of values, 14 bits in size.
    def write_awg(self, arr_vals):
        # initially, set the address, data and w_en to 0
        self.set("logic_sequence_awg_reg_addr", 0)
        self.set("logic_sequence_awg_reg_data", 0)
        self.set("logic_sequence_awg_reg_wen", 0)
        for i, val in enumerate(arr_vals):
            # set the given data
            val = max(-8192, min(8191, int(val)))
            self.set("logic_sequence_awg_reg_addr", i)
            # ensure the value is 14 bits wide
            self.set("logic_sequence_awg_reg_data", val & 0x3FFF)
            # pulse write enable
            self.set("logic_sequence_awg_reg_wen", 1)
            self.set("logic_sequence_awg_reg_wen", 0)
        # once write sequence is done, unset the values to defualts
        self.set("logic_sequence_awg_reg_addr", 0)
        self.set("logic_sequence_awg_reg_data", 0)
        self.set("logic_sequence_awg_reg_wen", 0)
        # AWG is given to be 1024 lines long
        # TODO: define this constant in linien_common so it can be changed/accessed later?

    # method to send reset signal to the device
    def reset_device(self):
        self.set("logic_sequence_reset_seq", 0)
        self.set("logic_sequence_reset_seq", 1)
        self.set("logic_sequence_reset_seq", 0)
        pass

    # convenience function to disarm/wipe certain sequences.
    def disarm_sequence(self, index):
        if index not in range(1, 5):
            raise ValueError(f"sequence index must be 1-4, got {index}")
        # step 1: disarm the sequence.
        one_hot = ~(1 << (index - 1)) & 0b1111
        self._armed_sequence = self._armed_sequence & one_hot
        self.set("logic_sequence_arm", self._armed_sequence)

        # step 2: wipe the series of instructions(?)

    # MULTIPLE TTL_SEQUENCE CHANGE
    # write_sequence should now have the index of which instruction its writing to as its first argument.
    # use _sequence_length to maintain length of each sequence.
    def write_sequence_config(self, sequence_blocks=None):
        """        
        
        if not self.parameters.lock.value:
            raise RuntimeError(
                "FSM regfile is only writable while the PID lock is active"
            )
            
        """
        if sequence_blocks is None:
            sequence_blocks = list(self.parameters.sequence_blocks.value)
        index = sequence_blocks[0]

        if index not in range(1, 5):
            raise ValueError(f"sequence index must be 1-4, got {index}")

        # queue enabled and PID off: hold it, newest submission per index wins
        if self.parameters.sequence_queue_enabled.value and not self.parameters.lock.value:
            self._pending_sequences[index] = sequence_blocks
            print(f"FSM regfile: sequence {index} queued until PID lock is on")
            return
        # written directly now, so drop any older queued copy of this index
        self._pending_sequences.pop(index, None)

        self.set("logic_sequence_fsm_reg_wen", 0)
        stride = 8
        # set the arm to 0
        # CHANGES:
        # recall arm was changed to be a 4 bit wide signal.
        # one hot encoded. Initially set to 0000
        # WAIT, note that this means *each time* a seqeunce is writte,
        # it "dearms" all the others!
        # instead, disarm only the signal being written to right now.


        # de-arm the signal being written to
        self._armed_sequence = self._armed_sequence & (~(1 << (index - 1)))
        self.set("logic_sequence_arm", self._armed_sequence)
        # first vlaue in sequence_blocks will be the index/offset being used.
        # rest of the values will be the actual instructions.
        instructions = sequence_blocks[1:]

        # recall that the base_addr is the 2 MSB of the reg addr.
        # dicatates where the intructions are being read from.
        # ASSUMES THAT THE PROVIDED INDEX IS 1-4, INDEX 1
        base_addr = (index - 1) << 7
        # iterate over the instructions in sequence_blocks.start (list)
        # base address should be determined by the index selected
        # index can be 1,2,3,4
        # this sets the
        for inst in instructions:
            # first, write the sin_en to the base address
            self.set("logic_sequence_fsm_reg_addr", base_addr)
            self.set("logic_sequence_fsm_reg_data", inst["en_sin"])
            self.set("logic_sequence_fsm_reg_wen", 1)
            self.set("logic_sequence_fsm_reg_wen", 0)
            # second, write the type of instruction to the base address offset by 1
            self.set("logic_sequence_fsm_reg_addr", base_addr + 1)
            self.set("logic_sequence_fsm_reg_data", inst["type"])
            # pulse the w_en to load it into the BRAM
            self.set("logic_sequence_fsm_reg_wen", 1)
            self.set("logic_sequence_fsm_reg_wen", 0)

            # iterate equal to the number of parameters
            for i, params in enumerate(inst["params"]):
                self.set("logic_sequence_fsm_reg_addr", base_addr + 2 + i)
                self.set("logic_sequence_fsm_reg_data", params)
                self.set("logic_sequence_fsm_reg_wen", 1)
                self.set("logic_sequence_fsm_reg_wen", 0)

            # increment the base_addr by the stride
            base_addr += stride
        # re-arm the sequence
        self._armed_sequence = self._armed_sequence | (1 << (index - 1))
        self.set("logic_sequence_arm", self._armed_sequence)
        # CHANGES: now num_blocks has to be specified for each sequence.
        self.set(f"logic_sequence_num_blocks_{index}", len(instructions) - 1)

    def _flush_pending_sequences(self, locked):
        if not locked or not self._pending_sequences:
            return
        pending, self._pending_sequences = self._pending_sequences, {}
        for index in sorted(pending):
            self.write_sequence_config(pending[index])
            print(f"FSM regfile: queued sequence {index} written")

    def write_sinusoid_config(self):
        self.set("logic_sequence_sinusoid_reg_addr", 0000)
        self.set("logic_sequence_sinusoid_reg_data", 0x0000)
        self.set("logic_sequence_sinusoid_en", 1)
        self.set("logic_sequence_sinusoid_active", 0)
        sinusoid_params = self.parameters.sinusoid_params.value
        for i in range(0, 5):
            self.set("logic_sequence_sinusoid_reg_addr", i)
            self.set("logic_sequence_sinusoid_reg_data", sinusoid_params[i])
            self.set("logic_sequence_sinusoid_en", 0b1)
            self.set("logic_sequence_sinusoid_en", 0b0)

        pass
        self.set("logic_sequence_sinusoid_active", 0b1)

    def activate_sinusoid(self):
        self.set("logic_sequence_sinusoid_active", 0b1)

    def deactivate_sinusoid(self):
        self.set("logic_sequence_sinusoid_active", 0b0)

    def write_registers(self):
        """Writes data from `parameters` to the FPGA."""

        def max_(val):
            return val if np.abs(val) <= 8191 else (8191 * val / np.abs(val))

        def phase_to_delay(phase):
            return int(phase / 360 * (1 << 14))

        if not self.parameters.dual_channel.value:
            factor_a = 256
            factor_b = 0
        else:
            factor_a, factor_b = convert_channel_mixing_value(
                self.parameters.channel_mixing.value
            )

        lock_changed = self.parameters.lock.value != self.control.exposed_is_locked
        self.control.exposed_is_locked = self.parameters.lock.value

        new = dict(
            # sweep run is 1 by default. The gateware automatically takes care of
            # stopping the sweep run after `request_lock` is set by setting
            # `sweep.clear`
            logic_sweep_run=1,
            logic_sweep_pause=int(self.parameters.sweep_pause.value),
            logic_sweep_step=int(
                DEFAULT_SWEEP_SPEED
                * self.parameters.sweep_amplitude.value
                / (2**self.parameters.sweep_speed.value)
            ),
            # NOTE: Sweep center is set by `logic_out_offset`.
            logic_sweep_min=-1 * max_(self.parameters.sweep_amplitude.value * 8191),
            logic_sweep_max=max_(self.parameters.sweep_amplitude.value * 8191),
            logic_mod_freq=(
                self.parameters.modulation_frequency.value
                if not self.parameters.pid_only_mode.value
                else 0
            ),
            logic_mod_amp=(
                self.parameters.modulation_amplitude.value
                if (self.parameters.modulation_frequency.value > 0)
                and (not self.parameters.pid_only_mode.value)
                else 0
            ),
            logic_dual_channel=int(self.parameters.dual_channel.value),
            logic_pid_only_mode=int(self.parameters.pid_only_mode.value),
            logic_chain_a_factor=factor_a,
            logic_chain_b_factor=factor_b,
            logic_chain_a_offset=twos_complement(
                int(self.parameters.offset_a.value), 14
            ),
            logic_chain_b_offset=twos_complement(
                int(self.parameters.offset_b.value), 14
            ),
            logic_out_offset=int(self.parameters.sweep_center.value * 8191),
            logic_combined_offset=twos_complement(
                self.parameters.combined_offset.value, 14
            ),
            logic_control_channel=self.parameters.control_channel.value,
            logic_mod_channel=self.parameters.mod_channel.value,
            logic_sweep_channel=self.parameters.sweep_channel.value,
            logic_slow_control_channel=self.parameters.slow_control_channel.value,
            slow_chain_pid_reset=not self.parameters.pid_on_slow_enabled.value,
            logic_analog_out_1=self.parameters.analog_out_1.value,
            logic_analog_out_2=self.parameters.analog_out_2.value,
            logic_analog_out_3=self.parameters.analog_out_3.value,
            logic_autolock_fast_target_position=self.parameters.autolock_target_position.value,  # noqa: E501
            logic_autolock_autolock_mode=self.parameters.autolock_mode.value,
            logic_autolock_robust_N_instructions=len(
                self.parameters.autolock_instructions.value
            ),
            logic_autolock_robust_time_scale=self.parameters.autolock_time_scale.value,
            logic_autolock_robust_final_wait_time=self.parameters.autolock_final_wait_time.value,  # noqa: E501
            # channel A
            fast_a_demod_delay=(
                phase_to_delay(self.parameters.demodulation_phase_a.value)
                if (self.parameters.modulation_frequency.value > 0)
                and (not self.parameters.pid_only_mode.value)
                else 0
            ),
            fast_a_demod_multiplier=self.parameters.demodulation_multiplier_a.value,
            fast_a_dx_sel=csrmap.signals.index("zero"),
            fast_a_y_tap=2,
            fast_a_dy_sel=csrmap.signals.index("zero"),
            fast_a_invert=int(self.parameters.invert_a.value),
            # channel B
            fast_b_demod_delay=(
                phase_to_delay(self.parameters.demodulation_phase_b.value)
                if (self.parameters.modulation_frequency.value > 0)
                and (not self.parameters.pid_only_mode.value)
                else 0
            ),
            fast_b_demod_multiplier=self.parameters.demodulation_multiplier_b.value,
            fast_b_dx_sel=csrmap.signals.index("zero"),
            fast_b_y_tap=1,
            fast_b_dy_sel=csrmap.signals.index("zero"),
            fast_b_invert=int(self.parameters.invert_b.value),
            # trigger on sweep
            scopegen_external_trigger=1,
            gpio_p_oes=0b11100000,
            gpio_n_oes=0b11111111,
            gpio_p_outs=self.parameters.gpio_p_out.value,
            gpio_n_outs=self.parameters.gpio_n_out.value,
            gpio_n_do0_en=csrmap.signals.index("zero"),
            gpio_n_do1_en=csrmap.signals.index("zero"),
            logic_slow_decimation=16,
        )

        for instruction_idx, [wait_for, peak_height] in enumerate(
            self.parameters.autolock_instructions.value
        ):
            new[f"logic_autolock_robust_peak_height_{instruction_idx}"] = peak_height
            new[f"logic_autolock_robust_wait_for_{instruction_idx}"] = wait_for

        if self.parameters.lock.value:
            # display combined error signal and control signal
            new.update(
                {
                    "scopegen_adc_a_sel": csrmap.signals.index(
                        "logic_combined_error_signal"
                        if not self.parameters.acquisition_raw_filter_enabled.value
                        else "logic_combined_error_signal_filtered"
                    ),
                    "scopegen_adc_a_q_sel": csrmap.signals.index("fast_b_x"),
                    "scopegen_adc_b_sel": csrmap.signals.index("logic_control_signal"),
                    "scopegen_adc_b_q_sel": csrmap.signals.index("zero"),
                }
            )
        else:
            # display both demodulated error signals (if dual channel mode) OR: display
            # demodulated error signal 1 + monitor signal
            new.update(
                {
                    "scopegen_adc_a_sel": csrmap.signals.index("fast_a_out_i"),
                    "scopegen_adc_a_q_sel": csrmap.signals.index("fast_a_out_q"),
                    "scopegen_adc_b_sel": csrmap.signals.index(
                        "fast_b_out_i"
                        if self.parameters.dual_channel.value
                        else "fast_b_x"
                    ),
                    "scopegen_adc_b_q_sel": csrmap.signals.index(
                        "fast_b_out_q" if self.parameters.dual_channel.value else "zero"
                    ),
                }
            )

        # filter out values that did not change
        new = dict(
            (k, v)
            for k, v in new.items()
            if (
                (k not in self.control._cached_data)
                or (self.control._cached_data.get(k) != v)
            )
        )
        self.control._cached_data.update(new)

        # pass sweep speed changes to acquisition process
        sweep_changed = self.parameters.sweep_speed.value != self._last_sweep_speed
        if sweep_changed:
            self._last_sweep_speed = self.parameters.sweep_speed.value
            self.acquisition.exposed_set_sweep_speed(self.parameters.sweep_speed.value)

        raw_acquisition_settings = (
            self.parameters.acquisition_raw_enabled.value,
            self.parameters.acquisition_raw_decimation.value,
        )
        if raw_acquisition_settings != self._last_raw_acquisition_settings:
            self._last_raw_acquisition_settings = raw_acquisition_settings
            self.acquisition.exposed_set_raw_acquisition(*raw_acquisition_settings)

        fpga_base_freq = 125e6

        self.set_iir(
            "logic_raw_acquisition_iir",
            *make_filter(
                "LP",
                f=self.parameters.acquisition_raw_filter_frequency.value
                / fpga_base_freq,
                k=1,
            ),
        )

        for k, v in new.items():
            self.set(k, int(v))

        if not self.parameters.lock.value and sweep_changed:
            # reset sweep for a short time if the scan range was changed this is needed
            # because otherwise it may take too long before the new scan range is
            # reached --> no scope trigger is sent
            self.set("logic_sweep_run", 0)
            self.set("logic_sweep_run", 1)

        kp = self.parameters.p.value
        ki = self.parameters.i.value
        kd = self.parameters.d.value
        slope = self.parameters.target_slope_rising.value
        control_channel, sweep_channel, slow_control_channel = (
            self.parameters.control_channel.value,
            self.parameters.sweep_channel.value,
            self.parameters.slow_control_channel.value,
        )

        def channel_polarity(channel):
            return (
                self.parameters.polarity_fast_out1.value,
                self.parameters.polarity_fast_out2.value,
                self.parameters.polarity_analog_out0.value,
            )[channel]

        if control_channel != sweep_channel:
            if channel_polarity(control_channel) != channel_polarity(sweep_channel):
                slope = not slope

        slow_strength = (
            self.parameters.pid_on_slow_strength.value
            if self.parameters.pid_on_slow_enabled.value
            else 0
        )
        slow_slope = (
            1
            if channel_polarity(slow_control_channel)
            == channel_polarity(control_channel)
            else -1
        )

        for chain in ("a", "b"):
            automatic = getattr(self.parameters, f"filter_automatic_{chain}").value
            # iir_idx means iir_c or iir_d
            for iir_idx in range(2):
                # iir_sub_idx means in-phase signal or quadrature signal
                for iir_sub_idx in range(2):
                    iir_name = (
                        f"fast_{chain}_iir_{('c', 'd')[iir_idx]}_{iir_sub_idx + 1}"
                    )

                    if automatic:
                        filter_enabled = True
                        filter_type = FilterType.LOW_PASS
                        filter_frequency = (
                            self.parameters.modulation_frequency.value / MHz * 1e6 / 2
                        )

                        # if the filter frequency is too low (< 10Hz), the IIR doesn't
                        # work properly anymore. In that case, don't filter. This is
                        # also helpful if the raw (not demodulated) signal should be
                        # displayed which can be achieved by setting modulation
                        # frequency to 0.
                        if filter_frequency < 10:
                            filter_enabled = False
                    else:
                        filter_enabled = getattr(
                            self.parameters, f"filter_{iir_idx + 1}_enabled_{chain}"
                        ).value
                        filter_type = getattr(
                            self.parameters, f"filter_{iir_idx + 1}_type_{chain}"
                        ).value
                        filter_frequency = getattr(
                            self.parameters, f"filter_{iir_idx + 1}_frequency_{chain}"
                        ).value

                    if not filter_enabled:
                        self.set_iir(iir_name, *make_filter("P", k=1))
                    else:
                        if filter_type == FilterType.LOW_PASS:
                            self.set_iir(
                                iir_name,
                                *make_filter(
                                    "LP", f=filter_frequency / fpga_base_freq, k=1
                                ),
                            )
                        elif filter_type == FilterType.HIGH_PASS:
                            self.set_iir(
                                iir_name,
                                *make_filter(
                                    "HP", f=filter_frequency / fpga_base_freq, k=1
                                ),
                            )
                        else:
                            raise Exception(
                                f"Unknown filter {filter_type} for {iir_name}"
                            )

        if lock_changed:
            if self.parameters.lock.value:
                # set PI parameters
                self.set_pid(kp, ki, kd, slope, reset=0, request_lock=1)
                self.set_slow_pid(slow_strength, slow_slope, reset=0)
            else:
                self.set_pid(0, 0, 0, slope, reset=1, request_lock=0)
                self.set_slow_pid(0, slow_slope, reset=1)
        else:
            if self.parameters.lock.value:
                # set new PI parameters
                self.set_pid(kp, ki, kd, slope)
                self.set_slow_pid(slow_strength, slow_slope)

    def set_pid(self, p, i, d, slope, reset=None, request_lock=None):
        if request_lock is not None:
            self.set("logic_autolock_request_lock", request_lock)

        sign = -1 if slope else 1
        self.set("logic_pid_kp", p * sign)
        self.set("logic_pid_ki", i * sign)
        self.set("logic_pid_kd", d * sign)

        if reset is not None:
            self.set("logic_pid_reset", reset)

    def set_slow_pid(self, strength, slope, reset=None):
        sign = slope
        self.set("slow_chain_pid_ki", strength * sign)

        if reset is not None:
            self.set("slow_chain_pid_reset", reset)

    def set(self, key, value):
        self.acquisition.exposed_set_csr(key, value)

    def set_iir(self, iir_name: str, b: list[float], a: list[float]) -> None:
        if self._iir_cache.get(iir_name) != (b, a):
            # as setting iir parameters takes some time, take care that we don't  do it
            # too often
            self.acquisition.exposed_set_iir_csr(iir_name, b, a)
            self._iir_cache[iir_name] = (b, a)


def twos_complement(num: int, N_bits: int) -> int:
    max_ = 1 << (N_bits - 1)
    full = 2 * max_
    if num < 0:
        num += full
    return num
