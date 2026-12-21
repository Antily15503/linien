# lock2ha copy of linien_gui/ui/general_panel.py -- generated from the original;
# only change: the global app is replaced by the per-lock LockContext.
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

from linien_common.common import (
    ANALOG_OUT_V,
    OutputChannel,
    convert_channel_mixing_value,
)
from linien_gui.config import UI_PATH
from linien_gui.ui.spin_box import CustomDoubleSpinBoxNoSign
from linien_gui.utils import param2ui
from linien_gui.double_lock_ui.context import DL_UI_PATH, current_lock_context
from PyQt5 import QtWidgets, uic


class GeneralPanel(QtWidgets.QWidget):
    analogOutComboBox1: CustomDoubleSpinBoxNoSign
    analogOutComboBox2: CustomDoubleSpinBoxNoSign
    analogOutComboBox3: CustomDoubleSpinBoxNoSign
    pidOnlyModeCheckBox: QtWidgets.QCheckBox
    fast_in_1_status: QtWidgets.QLabel
    fast_in_2_status: QtWidgets.QLabel
    dualChannelCheckBox: QtWidgets.QCheckBox
    dualChannelMixingGroupBox: QtWidgets.QGroupBox
    channelMixingSlider: QtWidgets.QSlider
    output_ports_group: QtWidgets.QGroupBox
    controlChannelComboBox: QtWidgets.QComboBox
    sweepChannelComboBox: QtWidgets.QComboBox
    slowControlComboBox: QtWidgets.QComboBox
    polaritySelectorGroupBox: QtWidgets.QGroupBox
    polarityContainerAnalogOut0: QtWidgets.QWidget
    polarityComboBoxAnalogOut0: QtWidgets.QComboBox
    polarityContainerFastOut1: QtWidgets.QWidget
    polarityComboBoxFastOut1: QtWidgets.QComboBox
    polarityContainerFastOut2: QtWidgets.QWidget
    polarityComboBoxFastOut2: QtWidgets.QComboBox
    modulationChannelComboBox: QtWidgets.QComboBox

    def __init__(self, *args, **kwargs) -> None:
        super(GeneralPanel, self).__init__(*args, **kwargs)
        uic.loadUi(DL_UI_PATH / "general_panel.ui", self)
        self.app = current_lock_context()
        self.app.connection_established.connect(self.on_connection_established)

        self.channelMixingSlider.valueChanged.connect(self.on_channel_mixing_changed)
        self.pidOnlyModeCheckBox.stateChanged.connect(self.on_pid_only_mode_changed)
        self.dualChannelCheckBox.stateChanged.connect(self.on_dual_channel_changed)
        self.modulationChannelComboBox.currentIndexChanged.connect(
            self.on_mod_channel_changed
        )
        self.controlChannelComboBox.currentIndexChanged.connect(
            self.on_control_channel_changed
        )
        self.sweepChannelComboBox.currentIndexChanged.connect(
            self.on_sweep_channel_changed
        )
        self.slowControlComboBox.currentIndexChanged.connect(
            self.on_slow_control_channel_changed
        )
        self.polarityComboBoxFastOut1.currentIndexChanged.connect(
            self.on_polarity_fast_out1_changed
        )
        self.polarityComboBoxFastOut2.currentIndexChanged.connect(
            self.on_polarity_fast_out2_changed
        )
        self.polarityComboBoxAnalogOut0.currentIndexChanged.connect(
            self.on_polarity_analog_out0_changed
        )

        for idx in range(1, 4):
            element: CustomDoubleSpinBoxNoSign = getattr(
                self, f"analogOutComboBox{idx}"
            )
            element.setKeyboardTracking(False)
            element.valueChanged.connect(
                lambda _, idx=idx: self.on_analog_out_changed(idx)
            )

    def on_connection_established(self) -> None:
        self.parameters = self.app.parameters
        self.control = self.app.control

        param2ui(self.parameters.pid_only_mode, self.pidOnlyModeCheckBox)

        def on_dual_channel_changed(value):
            # lock2ha: dual channel is not available, each lock owns one input
            self.set_input_labels()
            return value

        param2ui(
            self.parameters.dual_channel,
            self.dualChannelCheckBox,
            on_dual_channel_changed,
        )

        param2ui(
            self.parameters.channel_mixing,
            self.channelMixingSlider,
            lambda value: value + 128,
        )
        # this is required to update the descriptive labels in the beginning
        self.on_channel_mixing_changed()

        param2ui(self.parameters.mod_channel, self.modulationChannelComboBox)
        param2ui(self.parameters.control_channel, self.controlChannelComboBox)
        param2ui(self.parameters.sweep_channel, self.sweepChannelComboBox)
        if self.app.lock_id == 1:
            param2ui(self.parameters.slow_control_channel, self.slowControlComboBox)

        param2ui(self.parameters.polarity_fast_out1, self.polarityComboBoxFastOut1)
        param2ui(self.parameters.polarity_fast_out2, self.polarityComboBoxFastOut2)
        param2ui(self.parameters.polarity_analog_out0, self.polarityComboBoxAnalogOut0)

        self.parameters.control_channel.add_callback(self.show_polarity_settings)
        self.parameters.sweep_channel.add_callback(self.show_polarity_settings)
        self.parameters.mod_channel.add_callback(self.show_polarity_settings)
        self.parameters.slow_control_channel.add_callback(self.show_polarity_settings)
        self.parameters.pid_on_slow_enabled.add_callback(self.show_polarity_settings)

        for idx in range(1, 4):
            param2ui(
                getattr(self.parameters, f"analog_out_{idx}"),
                getattr(self, f"analogOutComboBox{idx}"),
                process_value=lambda v: ANALOG_OUT_V * v,
            )

        def on_pid_only_mode_changed(pid_only_mode_enabled):
            """Disables controls that are irrelevant if PID-only mode is enabled"""
            widgets_to_disable = (
                self.output_ports_group,
                self.input_ports_group,
            )
            for widget in widgets_to_disable:
                widget.setEnabled(not pid_only_mode_enabled)

        self.parameters.pid_only_mode.add_callback(on_pid_only_mode_changed)

        self.apply_lock_io_restrictions()

    def apply_lock_io_restrictions(self) -> None:
        """lock2ha: Lock 1 only uses IN 1 / OUT 1, Lock 2 only uses IN 2 / OUT 2."""
        out = self.app.info["fast_out_index"]

        def fix(combo_box, parameter, value):
            if parameter.value != value:
                parameter.value = value
            combo_box.blockSignals(True)
            combo_box.setCurrentIndex(value)
            combo_box.blockSignals(False)
            combo_box.setEnabled(False)
            combo_box.setToolTip(f"{self.app.name} always uses {self.app.info['output']}")

        fix(self.controlChannelComboBox, self.parameters.control_channel, out)
        fix(self.sweepChannelComboBox, self.parameters.sweep_channel, out)
        fix(self.modulationChannelComboBox, self.parameters.mod_channel, out)

        # no dual channel: the other input belongs to the other lock
        if self.parameters.dual_channel.value:
            self.parameters.dual_channel.value = False
        self.dualChannelCheckBox.setChecked(False)
        self.dualChannelCheckBox.setEnabled(False)
        self.set_input_labels()

        if self.app.lock_id == 1:
            # slow control may use ANALOG OUT 0 but not FAST OUT 2 (that is Lock 2's)
            self.slowControlComboBox.model().item(1).setEnabled(False)
            if (
                self.parameters.pid_on_slow_enabled.value
                and self.parameters.slow_control_channel.value == 1
            ):
                self.parameters.pid_on_slow_enabled.value = False
                self.slowControlComboBox.blockSignals(True)
                self.slowControlComboBox.setCurrentIndex(3)  # "disabled"
                self.slowControlComboBox.blockSignals(False)

        if self.app.lock_id == 2:
            # slow PID (ANALOG OUT 0) and ANALOG OUT 1-3 belong to Lock 1; shown here
            # read-only
            if self.parameters.pid_on_slow_enabled.value:
                self.parameters.pid_on_slow_enabled.value = False
            self.slowControlComboBox.blockSignals(True)
            self.slowControlComboBox.setCurrentIndex(3)  # "disabled"
            self.slowControlComboBox.blockSignals(False)
            self.slowControlComboBox.setEnabled(False)
            self.slowControlComboBox.setToolTip("Slow control is part of Lock 1")
            self.polarityComboBoxAnalogOut0.setEnabled(False)
            for idx in range(1, 4):
                box = getattr(self, f"analogOutComboBox{idx}")
                box.setEnabled(False)
                box.setToolTip("ANALOG OUT 1-3 are set in the Lock 1 window")

        self.control.write_registers()

    def set_input_labels(self) -> None:
        self.dualChannelMixingGroupBox.setVisible(False)
        own, other = (
            (self.fast_in_1_status, self.fast_in_2_status)
            if self.app.lock_id == 1
            else (self.fast_in_2_status, self.fast_in_1_status)
        )
        own.setText(f"error signal ({self.app.name})")
        other.setText(f"used by {'Lock 2' if self.app.lock_id == 1 else 'Lock 1'}")

    def on_analog_out_changed(self, idx):
        getattr(self.parameters, f"analog_out_{idx}").value = int(
            getattr(self, f"analogOutComboBox{idx}").value() / ANALOG_OUT_V
        )
        self.control.write_registers()

    def on_channel_mixing_changed(self):
        value = int(self.channelMixingSlider.value()) - 128
        self.parameters.channel_mixing.value = value
        self.control.write_registers()

        # update channel mixing slider
        a_value, b_value = convert_channel_mixing_value(value)
        self.chain_a_factor.setText(f"{a_value}")
        self.chain_b_factor.setText(f"{b_value}")

    def on_pid_only_mode_changed(self):
        self.parameters.pid_only_mode.value = int(
            self.pidOnlyModeCheckBox.checkState() > 0
        )
        self.control.write_registers()

    def on_dual_channel_changed(self):
        self.parameters.dual_channel.value = int(
            self.dualChannelCheckBox.checkState() > 0
        )
        self.control.write_registers()

    def on_mod_channel_changed(self, channel):
        self.parameters.mod_channel.value = channel
        self.control.write_registers()

    def on_control_channel_changed(self, channel):
        self.parameters.control_channel.value = channel
        self.control.write_registers()

    def on_slow_control_channel_changed(self, channel):
        if channel > 2:
            # disabled state
            self.parameters.pid_on_slow_enabled.value = False
        else:
            self.parameters.slow_control_channel.value = channel
            self.parameters.pid_on_slow_enabled.value = True
        self.control.write_registers()

    def on_sweep_channel_changed(self, channel):
        self.parameters.sweep_channel.value = channel
        self.control.write_registers()

    def on_polarity_fast_out1_changed(self, polarity):
        self.parameters.polarity_fast_out1.value = bool(polarity)
        self.control.write_registers()

    def on_polarity_fast_out2_changed(self, polarity):
        self.parameters.polarity_fast_out2.value = bool(polarity)
        self.control.write_registers()

    def on_polarity_analog_out0_changed(self, polarity):
        self.parameters.polarity_analog_out0.value = bool(polarity)
        self.control.write_registers()

    def show_polarity_settings(self, *args):
        used_channels = {
            self.parameters.control_channel.value,
            self.parameters.sweep_channel.value,
        }

        if self.parameters.pid_on_slow_enabled.value:
            used_channels.add(self.parameters.slow_control_channel.value)

        self.polaritySelectorGroupBox.setVisible(len(used_channels) > 1)
        self.polarityContainerFastOut1.setVisible(
            OutputChannel.FAST_OUT1 in used_channels
        )
        self.polarityContainerFastOut2.setVisible(
            OutputChannel.FAST_OUT2 in used_channels
        )
        self.polarityContainerAnalogOut0.setVisible(
            OutputChannel.ANALOG_OUT0 in used_channels
        )
