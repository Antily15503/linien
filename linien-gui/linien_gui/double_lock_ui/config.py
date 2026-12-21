"""
Settings for the lock2ha (two locks on one Red Pitaya) GUI.

Lock 1 uses the existing server parameters unchanged (kp -> ``p``, ``lock`` ...).
Lock 2 uses the same names with ``LOCK2_PREFIX`` in front (``2lock_p``,
``2lock_lock`` ...). These do not exist on the server yet, so they are placeholders
until the server side is written.
"""

# ---------------------------------------------------------------------------------
# TESTING = True  -> nothing belonging to lock 2 is sent to the server. Lock 2's
#                    parameters live only in the GUI (local placeholders) and its
#                    control calls are logged and dropped. Lock 1 works normally.
# TESTING = False -> lock 2 parameters / calls are sent to the server the normal way
#                    (server must provide the LOCK2_PREFIX parameters, otherwise the
#                    GUI raises AttributeError on connect).
# ---------------------------------------------------------------------------------
TESTING = True

# Prefix of lock 2's server-side parameter and control-method names.
# NOTE: "2lock_" starts with a digit, so on the server it can only be created via
# setattr(...)/getattr(...) (``self.2lock_p = ...`` is a Python syntax error).
# Change it here only -- every lock 2 name in the GUI is built from this constant.
LOCK2_PREFIX = "2lock_"

# Control (rpyc) methods that act on one specific lock. For lock 2 they are called as
# ``exposed_<LOCK2_PREFIX><name>`` (e.g. ``exposed_2lock_start_lock``).
# To make both windows drive ONE shared TTL sequence instead of one per lock, remove
# "write_sequence_config" here and add "sequence_blocks"/"sequence_arm"/
# "sequence_init_v" to SHARED_PARAMETERS.
LOCK2_CONTROL_METHODS = {
    "start_lock",
    "start_autolock",
    "start_optimization",
    "start_sweep",
    "start_psd_acquisition",
    "start_pid_optimization",
    "write_sequence_config",
}

# Control methods that are shared by both locks but still count as "sending lock 2
# data" (they push lock 2's register values) -> dropped for lock 2 while TESTING.
LOCK2_GATED_SHARED_METHODS = {
    "write_registers",
}

# Parameters that physically exist once on the board. The lock 2 window shows lock 1's
# value (read-only, widgets disabled) instead of a "2lock_" copy.
SHARED_PARAMETERS = {
    "analog_out_1",
    "analog_out_2",
    "analog_out_3",
    "gpio_p_out",
    "gpio_n_out",
    "slow_control_channel",
    "pid_on_slow_strength",
    "polarity_analog_out0",
}

# Starting values of lock 2's local placeholders (TESTING = True). Every other
# placeholder starts with lock 1's current value.
LOCK2_PLACEHOLDER_START_VALUES = {
    "to_plot": None,
    "signal_stats": None,
    "acquisition_raw_data": None,
    "psd_data_partial": None,
    "psd_data_complete": None,
    "lock": False,
    "task": None,
    "autolock_running": False,
    "autolock_preparing": False,
    "autolock_watching": False,
    "autolock_failed": False,
    "autolock_locked": False,
    "autolock_retrying": False,
    "autolock_percentage": 0,
    "optimization_running": False,
    "optimization_approaching": False,
    "optimization_failed": False,
    "psd_acquisition_running": False,
    "psd_optimization_running": False,
    "pid_on_slow_enabled": False,
    "dual_channel": False,
    "sequence_blocks": [],
    "sequence_arm": False,
}

# I/O of each lock. Output index = item index of the output dropdowns in the general
# panel (0 = FAST OUT 1, 1 = FAST OUT 2).
LOCKS = {
    1: {"name": "Lock 1", "input": "IN 1", "output": "OUT 1", "fast_out_index": 0},
    2: {"name": "Lock 2", "input": "IN 2", "output": "OUT 2", "fast_out_index": 1},
}
