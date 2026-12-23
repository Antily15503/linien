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

import logging
import pickle
import subprocess
from pathlib import Path
from random import random
from threading import Event, Thread
from time import monotonic, sleep
from typing import Any, Optional

import numpy as np
from linien_common.common import DECIMATION, MAX_N_POINTS, N_POINTS
from linien_common.config import ACQUISITION_PORT
from linien_server.csr import PythonCSR
from pyrp3.board import RedPitaya  # type: ignore
from pyrp3.instrument import TriggerSource  # type: ignore
from rpyc import Service
from rpyc.utils.server import ThreadedServer
from linien_server.autolock.sequence_relock import SequenceRelock

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


class AcquisitionService(Service):
    def __init__(self) -> None:
        super(AcquisitionService, self).__init__()
        stop_nginx()
        flash_fpga()

        self.red_pitaya = RedPitaya()
        self.csr = PythonCSR(self.red_pitaya)
        self.sequence_relock = SequenceRelock(csr=self.csr)
        self._sequence_was_active = False
        self.csr_queue: list[tuple[str, int]] = []
        self.csr_iir_queue: list[tuple[str, list[float], list[float]]] = []

        # sequences waiting for the running one to finish: {index: (words, last_block)}
        self.sequence_queue: dict[int, tuple] = {}
        self.sequences_to_disarm: list[int] = []
        self.sequence_armed = 0
        # what is already in the FPGA's sequence memory, so only changes are written
        self.sequence_memory: dict[int, int] = {}
        self.sequence_last_block: dict[int, int] = {}

        self.data: bytes | None = pickle.dumps(None)
        self.data_was_raw = False
        self.data_hash: float | None = None
        self.data_uuid: float | None = None

        self.locked = False
        self.exposed_set_sweep_speed(9)
        # when self.locked is set to True, this doesn't mean that the lock is really on.
        # It just means that the lock is requested and that the gateware waits until the
        # sweep is at the correct position for the lock. Therefore, when self.locked is
        # set, the acquisition process waits for confirmation from the gateware that the
        # lock is actually running.
        self.confirmed_that_in_lock = False

        self.fetch_additional_signals = True
        self.raw_acquisition_enabled = False
        self.raw_acquisition_decimation = 0

        self.dual_channel = False

        self.stop_event = Event()
        self.pause_event = Event()
        self.skip_next_data_event = Event()

        self.thread = Thread(
            target=self._acquisition_loop,
            args=(
                self.stop_event,
                self.pause_event,
                self.skip_next_data_event,
            ),
            daemon=True,
        )
        self.thread.start()

    def _acquisition_loop(
        self, stop_event: Event, pause_event: Event, skip_next_data_event: Event
    ) -> None:
        while not stop_event.is_set():
            self._write_csr_queue()

            if self.sequence_queue or self.sequences_to_disarm:
                try:
                    self._update_sequences()
                except Exception:
                    # never let a bad sequence kill the acquisition thread
                    logger.exception("Writing the sequence failed")
                    self.sequence_memory.clear()
                    self.sequence_last_block.clear()

            while self.csr_iir_queue:
                name, b, a = self.csr_iir_queue.pop(0)
                self.csr.set_iir(name, b, a)

            # --- sequence relock: detect falling edge of o_active ---
            try:
                seq_active = self.sequence_relock.is_sequence_active()
            except KeyError:
                # logic_sequence_status missing from csrmap — gateware/csrmap
                # mismatch (e.g. stale csrmap.py vs flashed gateware.bin).
                # falling-edge detection is disabled until that's resolved.
                seq_active = False
                logger.debug("Failed to relock: key error")
                logger.info("Failed to relock: key error")

            if seq_active:
                self._sequence_was_active = True

                # NOTE: removed for testing
            # if self._sequence_was_active and not seq_active:
            #    self._sequence_was_active = False
            #    logger.debug("sequence finished, attempting relock")
            #    # success = self.sequence_relock.handle_sequence_done()
            #    if not success:
            #        logger.error("sequence relock failed: PID did not recover lock")
            #    # skip next data — PID is settling, don't send garbage to GUI
            #    skip_next_data_event.set()
            #    continue

            if self.locked and not self.confirmed_that_in_lock:
                self.confirmed_that_in_lock = bool(
                    self.csr.get("logic_autolock_lock_running")
                )
                if not self.confirmed_that_in_lock:
                    sleep(0.05)
                    continue

            if pause_event.is_set():
                sleep(0.05)
                continue

            # check that scope is triggered; copied from
            # https://github.com/RedPitaya/RedPitaya/blob/14cca62dd58f29826ee89f4b28901602f5cdb1d8/api/src/oscilloscope.c#L115  # noqa: E501
            if not (self.red_pitaya.scope.read(0x1 << 2) & 0x4) <= 0:
                sleep(0.05)
                continue

            if self.raw_acquisition_enabled:
                data_raw = self.read_data_raw(
                    0x10000, self.red_pitaya.scope.write_pointer_trigger, MAX_N_POINTS
                )
                is_raw = True
            else:
                data = self.read_data()
                is_raw = False

            if pause_event.is_set():
                # it may seem strange that we check this here a second time. Reason:
                # `read_data` takes some time and if in the mean time acquisition
                # was paused, we do not want to send the data
                continue

            if skip_next_data_event.is_set():
                skip_next_data_event.clear()
            else:
                if self.raw_acquisition_enabled:
                    self.data = pickle.dumps(data_raw)
                else:
                    self.data = pickle.dumps(data)
                self.data_was_raw = is_raw
                self.data_hash = random()

            self.program_acquisition_and_rearm()

    def _write_csr_queue(self) -> None:
        while self.csr_queue:
            key, value = self.csr_queue.pop(0)
            self.csr.set(key, value)

    def _wait_for_sequence(self, active: bool, timeout: float) -> bool:
        """Poll until a sequence is running (or not). Returns False on timeout."""
        deadline = monotonic() + timeout
        while self.sequence_relock.is_sequence_active() != active:
            if monotonic() > deadline or self.stop_event.is_set():
                return False
            # keep serving other writes, e.g. a lock request
            self._write_csr_queue()
            sleep(0.0001)
        return True

    def _update_sequences(self) -> None:
        """
        Write waiting sequences without disturbing the shots.

        The FSM reads each block only when it reaches it. A block that has already
        been read in the current shot can therefore be overwritten safely: the change
        only takes effect in the next shot. The trigger stays armed throughout,
        because disarming it, even briefly, can make the FPGA miss a shot.
        """
        while self.sequences_to_disarm:
            self._set_armed(self.sequences_to_disarm.pop(0), False)

        for index in sorted(self.sequence_queue):
            submitted = self.sequence_queue.pop(index, None)
            if submitted is None:
                continue
            words, last_block = submitted
            changed = [w for w in words if self.sequence_memory.get(w[0]) != w[1]]
            same_length = self.sequence_last_block.get(index) == last_block
            armed = bool(self.sequence_armed & (1 << (index - 1)))

            if armed and same_length and not changed:
                logger.info(f"Sequence {index} unchanged: nothing written to the FPGA")
                continue

            read_times = self._block_read_times(index, last_block) if armed else None
            if read_times is None or not same_length:
                self._replace_sequence(index, changed, last_block)
                continue

            # Find the start of a shot. Noticing it late is harmless, it only makes
            # us wait longer than necessary.
            self._wait_for_sequence(active=False, timeout=2)
            triggered = self._wait_for_sequence(active=True, timeout=0.3)
            shot_start = monotonic()

            # Overwrite each block just after it was read. That leaves almost a full
            # shot cycle until it is read again, so delays here don't matter.
            for block, read_time in enumerate(read_times):
                first_addr = ((index - 1) << 7) + 8 * block
                block_words = [w for w in changed if 0 <= w[0] - first_addr < 8]
                if not block_words:
                    continue
                while (
                    triggered
                    and monotonic() < shot_start + read_time + 1e-3
                    and not self.stop_event.is_set()
                ):
                    self._write_csr_queue()
                    sleep(0.0005)
                self._write_words(block_words)

            logger.info(
                f"Sequence {index} updated for the next shot: {len(changed)} values, "
                f"done {(monotonic() - shot_start) * 1e3:.1f} ms into this shot"
                + ("" if triggered else " (no triggers seen)")
            )

    def _block_read_times(self, index: int, last_block: int) -> list[float] | None:
        """
        When the FSM reads each block, in seconds from the start of a shot. None if
        this can't be determined.
        """
        base_addr = (index - 1) << 7
        cycles, times = 0, []
        for block in range(last_block + 1):
            times.append(cycles / 125e6)
            block_type = self.sequence_memory.get(base_addr + 8 * block + 1)
            # position of the duration for delay, linear ramp and direct jump
            offset = {0: 3, 1: 5, 2: 3}.get(block_type)
            if offset is None:
                return None
            cycles += self.sequence_memory[base_addr + 8 * block + offset]
        return times

    def _replace_sequence(self, index: int, words, last_block: int) -> None:
        """Write a sequence that is new or has a different structure."""
        self._set_armed(index, False)
        if not self._wait_for_sequence(active=False, timeout=10):
            logger.warning(f"Sequence {index} is still running, replacing it anyway")
        self._write_words(words)
        self.csr.set(f"logic_sequence_num_blocks_{index}", last_block)
        self.sequence_last_block[index] = last_block
        self._set_armed(index, True)
        logger.info(f"Sequence {index} replaced: {len(words)} values")

    def _write_words(self, words) -> None:
        for addr, value in words:
            self.csr.set("logic_sequence_fsm_reg_addr", addr)
            self.csr.set("logic_sequence_fsm_reg_data", value)
            self.csr.set("logic_sequence_fsm_reg_wen", 1)
            self.csr.set("logic_sequence_fsm_reg_wen", 0)
            self.sequence_memory[addr] = value

    def _set_armed(self, index: int, armed: bool) -> None:
        bit = 1 << (index - 1)
        self.sequence_armed = (
            self.sequence_armed | bit if armed else self.sequence_armed & ~bit
        )
        self.csr.set("logic_sequence_arm", self.sequence_armed)

    def exposed_submit_sequence(self, index: int, words, last_block: int) -> None:
        self.sequence_queue[index] = (tuple(words), last_block)

    def exposed_disarm_sequence(self, index: int) -> None:
        self.sequence_queue.pop(index, None)
        self.sequences_to_disarm.append(index)

    def read_data(self) -> dict[str, np.ndarray]:
        signals = []

        channel_offsets = [0x10000]
        if self.fetch_additional_signals or self.locked:
            channel_offsets.append(0x20000)

        for channel_offset in channel_offsets:
            channel_data = self.read_data_raw(
                channel_offset,
                self.red_pitaya.scope.write_pointer_trigger,
                N_POINTS,
            )

            for sub_channel_idx in (0, 1):
                signals.append(channel_data[sub_channel_idx])

        signals_named = {}

        if not self.locked:
            signals_named["error_signal_1"] = signals[0]

            if self.fetch_additional_signals and len(signals) >= 3:
                signals_named["error_signal_1_quadrature"] = signals[2]

            if self.dual_channel:
                signals_named["error_signal_2"] = signals[1]
                if self.fetch_additional_signals and len(signals) >= 3:
                    signals_named["error_signal_2_quadrature"] = signals[3]
            else:
                signals_named["monitor_signal"] = signals[1]

        else:
            signals_named["error_signal"] = signals[0]
            signals_named["control_signal"] = signals[1]

            if not self.dual_channel and len(signals) >= 3:
                signals_named["monitor_signal"] = signals[2]

        slow_out = self.csr.get("logic_slow_value")
        slow_out = slow_out if slow_out <= 8191 else slow_out - 16384
        signals_named["slow_control_signal"] = slow_out

        return signals_named

    def read_data_raw(
        self, offset: int, addr: int, data_length: int
    ) -> tuple[Any, ...]:
        max_data_length = 16383
        if data_length + addr > max_data_length:
            to_read_later = data_length + addr - max_data_length
            data_length -= to_read_later
        else:
            to_read_later = 0

        # raw data contains two signals:
        #   2'h0,adc_b_rd,2'h0,adc_a_rd
        #   i.e.: 2 zero bits, channel b (14 bit), 2 zero bits, channel a (14 bit)
        # .copy() is required, because np.frombuffer returns a readonly array
        raw_data = self.red_pitaya.scope.reads(offset + (4 * addr), data_length).copy()

        # raw_data is an array of 32-bit ints. We cast it to 16 bit --> each original
        # int is split into two ints
        raw_data.dtype = np.int16

        # sign bit is at position 14, but we have 16 bit ints
        raw_data[raw_data >= 2**13] -= 2**14

        # order is such that we have first the signal a then signal b
        signals = tuple(raw_data[signal_idx::2] for signal_idx in (0, 1))

        if to_read_later > 0:
            additional_raw_data = self.read_data_raw(offset, 0, to_read_later)
            signals = tuple(
                np.append(signals[signal_idx], additional_raw_data[signal_idx])
                for signal_idx in (0, 1)
            )

        return signals

    def program_acquisition_and_rearm(self, trigger_delay=16384):
        """Program the acquisition settings and rearm acquisition."""
        if not self.locked:
            target_decimation = 2 ** (self.sweep_speed + int(np.log2(DECIMATION)))

            self.red_pitaya.scope.data_decimation = target_decimation
            self.red_pitaya.scope.trigger_delay = int(trigger_delay / DECIMATION) - 1

        elif self.raw_acquisition_enabled:
            self.red_pitaya.scope.data_decimation = 2**self.raw_acquisition_decimation
            self.red_pitaya.scope.trigger_delay = trigger_delay

        else:
            self.red_pitaya.scope.data_decimation = 1
            self.red_pitaya.scope.trigger_delay = int(trigger_delay / DECIMATION) - 1

        self.red_pitaya.scope.rearm(trigger_source=TriggerSource.ext_posedge)

    def exposed_return_data(
        self, last_hash: Optional[float]
    ) -> tuple[
        bool,
        float | None,
        bool | None,
        bytes | None,
        float | None,
    ]:
        no_data_available = self.data_hash is None
        data_not_changed = self.data_hash == last_hash
        if data_not_changed or no_data_available or self.pause_event.is_set():
            return False, None, None, None, None
        else:
            return True, self.data_hash, self.data_was_raw, self.data, self.data_uuid

    def exposed_set_sweep_speed(self, speed):
        self.sweep_speed = speed
        # if a slow acqisition is currently running and we change the sweep speed we
        # don't want to wait until it finishes
        self.program_acquisition_and_rearm()

    def exposed_set_lock_status(self, locked: bool) -> None:
        self.locked = locked
        self.confirmed_that_in_lock = False

    def exposed_set_fetch_additional_signals(self, fetch: bool) -> None:
        self.fetch_additional_signals = fetch

    def exposed_set_raw_acquisition(self, enabled: bool, decimation: int) -> None:
        self.raw_acquisition_enabled = enabled
        self.raw_acquisition_decimation = decimation

    def exposed_set_dual_channel(self, dual_channel):
        self.dual_channel = dual_channel

    def exposed_set_csr(self, key: str, value: int) -> None:
        self.csr_queue.append((key, value))

    def exposed_set_iir_csr(self, name: str, b: list[float], a: list[float]) -> None:
        self.csr_iir_queue.append((name, b, a))

    def exposed_stop_acquisition(self) -> None:
        self.stop_event.set()
        self.thread.join()
        start_nginx()

    def exposed_pause_acquisition(self):
        self.pause_event.set()
        self.data_hash = None
        self.data = None

    def exposed_continue_acquisition(self, uuid: Optional[float]) -> None:
        self.program_acquisition_and_rearm()
        sleep(0.01)
        # resetting data here is not strictly required but we want to be on the safe
        # side
        self.data_hash = None
        self.data = None
        self.pause_event.clear()
        self.data_uuid = uuid
        # if we are sweeping, we have to skip one data set because an incomplete sweep
        # may have been recorded. When locked, this does not matter
        if self.confirmed_that_in_lock:
            self.skip_next_data_event.clear()
        else:
            self.skip_next_data_event.set()


def flash_fpga():
    filepath = Path(__file__).resolve().parent / "gateware.bin"
    logger.debug("Using fpgautil to deploy gateware.")
    subprocess.Popen(["/opt/redpitaya/bin/fpgautil", "-b", str(filepath)]).wait()


def start_nginx():
    subprocess.Popen(["systemctl", "start", "redpitaya_nginx.service"])


def stop_nginx():
    subprocess.Popen(["systemctl", "stop", "redpitaya_nginx.service"]).wait()
    subprocess.Popen(["systemctl", "stop", "redpitaya_scpi.service"]).wait()


if __name__ == "__main__":
    threaded_server = ThreadedServer(AcquisitionService(), port=ACQUISITION_PORT)
    logger.debug(f"Starting AcquisitionService on port {ACQUISITION_PORT}")
    threaded_server.start()