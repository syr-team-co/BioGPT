"""A per-request cancellation boundary. No tools run on the transport thread.

Closing a client alone may block on a stalled socket read. Shut down the socket
first when the transport exposes one; connecting requests remain timeout-bound.
Late responses are never returned after cancellation, even if a provider ignores
connection closure. This does not claim to cancel generation on the remote server.
"""
import socket
import threading
from contextvars import copy_context


def close_response(response):
    raw = getattr(response, "raw", None)
    connection = getattr(raw, "_connection", None)
    sock = getattr(connection, "sock", None)
    if sock is None:
        sock = getattr(getattr(getattr(getattr(raw, "_fp", None), "fp", None), "raw", None), "_sock", None)
    stream = getattr(response, "extensions", {}).get("network_stream")
    if sock is None and stream is not None:
        sock = stream.get_extra_info("socket")
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    response.close()


class CancellableRequest:
    def __init__(self):
        self.cancelled = threading.Event()
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._callbacks = []
        self.value = None
        self.error = None

    def is_set(self):
        return self.cancelled.is_set()

    def register(self, callback):
        with self._lock:
            cancelled = self.is_set()
            if not cancelled:
                self._callbacks.append(callback)
        if cancelled:
            self._close(callback)

    @staticmethod
    def _close(callback):
        try:
            callback()
        except Exception:
            pass

    def cancel(self):
        with self._lock:
            if self.is_set():
                return
            self.cancelled.set()
            callbacks, self._callbacks = self._callbacks, []
        # A transport's close must not block the control/acknowledgement thread.
        for callback in callbacks:
            threading.Thread(target=self._close, args=(callback,), daemon=True,
                             name="model-request-close").start()

    def expire(self, error):
        """Release a waiter even if a transport is stuck outside its read loop.

        Only this request is cancelled. A late worker result cannot overwrite
        the terminal error or execute a tool on the caller's behalf.
        """
        with self._lock:
            if self.done.is_set() or self.is_set():
                return False
            self.error = error
            self.cancelled.set()
            callbacks, self._callbacks = self._callbacks, []
            self.done.set()
        for callback in callbacks:
            threading.Thread(target=self._close, args=(callback,), daemon=True,
                             name="model-timeout-close").start()
        return True

    def start(self, invoke):
        def run():
            value, error = None, None
            try:
                value = invoke(self)
            except Exception as exc:
                error = exc
            finally:
                with self._lock:
                    if not self.done.is_set():
                        self.value, self.error = value, error
                    self._callbacks.clear()
                    self.done.set()
        context = copy_context()
        threading.Thread(target=lambda: context.run(run), daemon=True, name="model-request").start()
        return self
