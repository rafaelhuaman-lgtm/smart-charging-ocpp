"""Mensajes de diagnostico fuera del bucle OCPP; cola acotada, nunca telemetria."""
import builtins
import queue
import sys
import threading
import time

_active = None


class AsyncOutput:
    def __init__(self, stream=None, capacity=2048):
        if isinstance(capacity,bool) or not isinstance(capacity,int) or capacity<1:
            raise ValueError('La cola de diagnostico debe tener capacidad positiva y acotada')
        self.stream = stream if stream is not None else sys.stdout
        self.queue = queue.Queue(maxsize=capacity)
        self.stop = threading.Event()
        self.written = self.dropped = self.errors = 0
        self.max_write_s = 0.0
        self.thread = threading.Thread(target=self._write, name='registro-evses', daemon=True)

    def _write(self):
        while not self.stop.is_set() or not self.queue.empty():
            try:
                text = self.queue.get(timeout=.05)
            except queue.Empty:
                continue
            started = time.monotonic()
            try:
                self.stream.write(text)
                self.stream.flush()
                self.written += 1
            except Exception:
                # Una falla del registro no modifica permisos ni mensajes OCPP.
                self.errors += 1
            finally:
                self.max_write_s = max(self.max_write_s, time.monotonic()-started)
                self.queue.task_done()

    def put(self, text):
        try:
            self.queue.put_nowait(text)
        except queue.Full:
            self.dropped += 1

    def stats(self):
        return dict(written=self.written, dropped=self.dropped, errors=self.errors,
                    pending=self.queue.qsize(), writer_alive=self.thread.is_alive(),
                    max_write_s=self.max_write_s)

    def __enter__(self):
        global _active
        if _active is not None:
            raise RuntimeError('Ya existe un escritor de diagnostico activo')
        _active = self
        self.thread.start()
        return self

    def __exit__(self, *args):
        global _active
        _active = None
        self.stop.set()
        # Se ejecuta fuera de asyncio al cerrar, no en el ciclo de control.
        self.thread.join(timeout=2)


def emit(*args, sep=' ', end='\n', file=None, flush=False):
    """Conserva print para pruebas/importaciones; el lanzador activa la cola."""
    if _active is None or file is not None:
        return builtins.print(*args, sep=sep, end=end, file=file, flush=flush)
    _active.put(sep.join(str(v) for v in args) + end)


def current_stats():
    return _active.stats() if _active is not None else None
