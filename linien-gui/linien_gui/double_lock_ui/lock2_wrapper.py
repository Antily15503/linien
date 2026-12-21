"""
Wrapper between the lock 2 window and the server.

Everything lock 2 sends goes through ``send_lock2``:

    if config.TESTING:  -> don't send anything to the server
    else:               -> send it the normal way

The lock 2 panels use ``Lock2Parameters`` / ``Lock2Control`` exactly like the normal
panels use ``client.parameters`` / ``client.control``; the name mapping
(``p`` -> ``2lock_p``) happens here.
"""

import logging
from typing import Any, Callable, Dict, Iterator, List, Tuple

from linien_client.remote_parameters import RemoteParameters
from linien_gui.double_lock_ui import config
from PyQt5 import QtCore

logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


def send_lock2(send: Callable[[], Any], description: str) -> Any:
    """The single gate for everything lock 2 sends to the server."""
    if config.TESTING:
        logger.debug(f"[TESTING] lock 2 not sent: {description}")
        return None
    return send()


def lock2_name(name: str) -> str:
    """Server-side name of a lock 2 parameter / control method."""
    return config.LOCK2_PREFIX + name


class Lock2Parameter:
    """Lock 2 version of one parameter; same interface as ``RemoteParameter``."""

    def __init__(self, parent: "Lock2Parameters", name: str, start_value: Any = None):
        self.name = name
        self.parent = parent
        self.server_name = lock2_name(name)
        self._local_value = start_value
        self._local_callbacks: List[Callable] = []

        lock1_param = getattr(parent.remote, name, None)
        self.use_cache = getattr(lock1_param, "use_cache", True)
        self.restorable = getattr(lock1_param, "restorable", False)
        self.loggable = getattr(lock1_param, "loggable", False)

    # -- the server-side object (only used when TESTING is False) --
    @property
    def _remote(self):
        return getattr(self.parent.remote, self.server_name)

    @property
    def value(self) -> Any:
        if config.TESTING:
            return self._local_value
        return self._remote.value

    @value.setter
    def value(self, value: Any) -> None:
        if config.TESTING:
            self._local_value = value
            logger.debug(f"[TESTING] lock 2 not sent: {self.server_name} = {value!r}")
            # mimic the server: callbacks fire asynchronously after a change
            QtCore.QTimer.singleShot(0, lambda v=value: self._notify(v))
            return
        send_lock2(
            lambda: setattr(self._remote, "value", value),
            f"{self.server_name} = {value!r}",
        )

    @property
    def log(self) -> bool:
        if config.TESTING:
            return False
        return self._remote.log

    @log.setter
    def log(self, value: bool) -> None:
        send_lock2(
            lambda: setattr(self._remote, "log", value),
            f"{self.server_name}.log = {value!r}",
        )

    def add_callback(self, callback: Callable, call_immediately: bool = False) -> None:
        if config.TESTING:
            self._local_callbacks.append(callback)
            if call_immediately:
                callback(self.value)
            return
        self._remote.add_callback(callback, call_immediately=call_immediately)

    def reset(self) -> None:
        send_lock2(lambda: self._remote.reset(), f"{self.server_name}.reset()")

    def update_cache(self, value: Any) -> None:
        if config.TESTING:
            self._local_value = value
        else:
            self._remote.update_cache(value)

    def _notify(self, value: Any) -> None:
        for callback in list(self._local_callbacks):
            callback(value)


class Lock2Parameters:
    """Lock 2 view of the server parameters; same interface as ``RemoteParameters``.

    ``parameters.p`` -> ``2lock_p`` on the server (or a local placeholder while
    TESTING). Names in ``config.SHARED_PARAMETERS`` return lock 1's parameter.
    """

    def __init__(self, remote: RemoteParameters):
        self.remote = remote
        self._params: Dict[str, Lock2Parameter] = {}

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name == "remote":
            raise AttributeError(name)
        if name in config.SHARED_PARAMETERS:
            return getattr(self.remote, name)
        if name not in self._params:
            if not hasattr(self.remote, name):
                # not a Linien parameter at all
                raise AttributeError(f"Unknown parameter {name}")
            if not config.TESTING and not hasattr(self.remote, lock2_name(name)):
                raise AttributeError(
                    f"Server has no parameter '{lock2_name(name)}' for lock 2. "
                    "Implement it on the server or set TESTING = True in "
                    "linien_gui/double_lock_ui/config.py."
                )
            if name in config.LOCK2_PLACEHOLDER_START_VALUES:
                start = config.LOCK2_PLACEHOLDER_START_VALUES[name]
            else:
                lock1_param = getattr(self.remote, name)
                # only use cached values: never ask the server for lock 1 data here
                start = getattr(lock1_param, "_cached_value", None)
            self._params[name] = Lock2Parameter(self, name, start)
        return self._params[name]

    def __iter__(self) -> Iterator[Tuple[str, Any]]:
        prefix = config.LOCK2_PREFIX
        for name, _ in self.remote:
            if name.startswith(prefix):
                continue
            yield name, getattr(self, name)

    def check_for_changed_parameters(self) -> None:
        # lock 2 parameters come through the same connection as lock 1's; the app
        # already polls client.parameters.check_for_changed_parameters()
        pass


class Lock2Control:
    """Lock 2 view of the server control; same interface as ``client.control``."""

    def __init__(self, remote_control: Any):
        self.remote = remote_control

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name == "remote":
            raise AttributeError(name)
        base = name[len("exposed_"):] if name.startswith("exposed_") else name

        if base in config.LOCK2_CONTROL_METHODS:
            server_name = "exposed_" + lock2_name(base)

            def lock2_method(*args, **kwargs):
                return send_lock2(
                    lambda: getattr(self.remote, server_name)(*args, **kwargs),
                    f"{server_name}(*{args}, **{kwargs})",
                )

            return lock2_method

        if base in config.LOCK2_GATED_SHARED_METHODS:

            def gated_method(*args, **kwargs):
                return send_lock2(
                    lambda: getattr(self.remote, name)(*args, **kwargs),
                    f"{name}(*{args}, **{kwargs})",
                )

            return gated_method

        if base == "set_parameter_log":

            def set_parameter_log(param_name: str, value: bool):
                if param_name not in config.SHARED_PARAMETERS:
                    param_name = lock2_name(param_name)
                return send_lock2(
                    lambda: self.remote.exposed_set_parameter_log(param_name, value),
                    f"set_parameter_log({param_name!r}, {value!r})",
                )

            return set_parameter_log

        # shared, board-wide calls (shutdown, InfluxDB logging, ...) go straight through
        return getattr(self.remote, name)
