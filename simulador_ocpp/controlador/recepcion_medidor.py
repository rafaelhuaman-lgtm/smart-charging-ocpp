"""Recepcion independiente y reproduccion causal con reloj monotono absoluto.

El productor publica muestras; nunca envia ordenes ni modifica la reserva.
Un solo consumidor decide y conserva las muestras intermedias para su historial.
"""
from collections import deque   # Mantener una cola de mediciones pendientes y retirar eficientemente la más antigua.
from itertools import chain   # Recorrer la primera medición y después las restantes como una única secuencia.
import math
import threading
import time


class ReceptorMedidor:
    def __init__(self, capacity=1000, clock=time.monotonic):
        if not isinstance(capacity, int) or capacity < 2:
            raise ValueError('Capacidad de recepcion invalida')
        self.clock = clock
        self.capacity = capacity
        self.condition = threading.Condition()
        self.pending = deque()
        self.current = None
        self.sequence = 0
        self.overflow = False
        self.finished = False
        self.error = None

    def publish(self, row, observed_at=None):
        with self.condition:
            observed = self.clock() if observed_at is None else observed_at
            now = self.clock()
            if not math.isfinite(row['t']) or not math.isfinite(observed) or not math.isfinite(now) or observed > now+1e-6:
                raise ValueError('Tiempo de adquisicion invalido o futuro: '
                                 f'source_t={row["t"]!r}, observed_monotonic={observed!r}, '
                                 f'now_monotonic={now!r}, advance_s={observed-now!r}')
            if self.current is not None and row['t'] <= self.current['t']:
                raise ValueError('Timestamp de medidor no creciente')
            self.sequence += 1
            sample = dict(row, received_monotonic=observed,
                          source_sequence=self.sequence)
            if len(self.pending) >= self.capacity:
                self.pending.popleft()
                self.overflow = True
            self.pending.append(sample)
            self.current = sample
            self.condition.notify_all()
            return dict(sample)

    def latest(self):
        with self.condition:
            if self.error:
                raise RuntimeError('Receptor de medidor: ' + self.error)
            return dict(self.current) if self.current is not None else None

    def take(self, timeout):
        with self.condition:
            self.condition.wait_for(lambda: self.pending or self.finished or self.error, timeout)
            if self.error:
                raise RuntimeError('Receptor de medidor: ' + self.error)
            if not self.pending:
                if self.finished:
                    raise StopIteration
                # El consumidor ejecutara la politica de caducidad; no refrescar el timestamp.
                return [], False
            batch, overflow = list(self.pending), self.overflow
            self.pending.clear()
            self.overflow = False
            return batch, overflow


class ReplayMedidor(ReceptorMedidor):
    def __init__(self, rows, capacity=1000, journal=None, transform=None, analysis=None):
        super().__init__(capacity)
        self.analysis = analysis
        self.rows = iter(rows)
        self.journal = journal
        self.transform = transform
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name='recepcion-medidor', daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _run(self):
        try:
            first = next(self.rows)
            origin = self.clock()
            for index, row in enumerate(chain([first], self.rows), 1):
                # Restar primero las fechas evita sumar el reloj monotono a un
                # epoch grande y perder precision. Una espera puede despertar
                # antes del plazo: comprobar el reloj, no asumir que ya llego.
                due = origin + (row['t'] - first['t'])
                if not math.isfinite(due):
                    raise ValueError(f'Plazo de reproduccion no finito: source_t={row["t"]!r}')
                while not self.stop_event.is_set():
                    remaining = due - self.clock()
                    if remaining <= 0:
                        break
                    self.stop_event.wait(remaining)
                if self.stop_event.is_set():
                    break
                if self.transform:
                    row = self.transform(dict(row), index)
                # La edad incluye un eventual retraso del productor; publicar tarde
                # NO convierte una muestra vieja en una medicion recien tomada.
                # Analizar antes de notificar al consumidor: base/reserva coherentes.
                if self.analysis is not None:
                    self.analysis.ingest(dict(row, received_monotonic=due))
                sample = self.publish(row, due)
                if self.journal:
                    self.journal({**sample, 'publication_lag_s': max(0, self.clock()-due)})
        except StopIteration:
            pass
        except Exception as exc:
            if self.analysis is not None:
                self.analysis.fail(exc)
            with self.condition:
                self.error = str(exc)
        finally:
            with self.condition:
                self.finished = True
                self.condition.notify_all()

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=2)


def delay_margin(reserve_kw, horizon_s, age_s, previous_cycle_s, interval_s, minimum_growth):
    """Margen empirico adicional, sin afirmar una cota fisica garantizada."""
    exposure = max(0, age_s) + max(0, previous_cycle_s - interval_s)
    return exposure * max(minimum_growth, reserve_kw / horizon_s)


def check_live_decision(receiver, sample, targets_kw, capacity_kw, minimum_reserve_kw,
                        extra_kw, began, max_age_s, max_cycle_s, clock=time.monotonic, continuity=None):
    now = clock()
    if now - began > max_cycle_s:
        raise TimeoutError('Duracion maxima de decision agotada; suspender carga')
    latest = receiver.latest()
    if latest is None:
        raise RuntimeError('Sin datos del receptor independiente')
    if any(e['kind'] == 'communication_loss' for e in latest.get('injected_events', [])):
        raise ConnectionError('Fallo de comunicacion INYECTADO durante decision')
    missing = latest.get('p') is None and latest.get('quality') in ('missing', 'base_missing', 'base_stale', 'source_silence')
    stale = now - sample['received_monotonic'] > max_age_s
    if missing or stale or sample.get('quality') == 'source_silence':
        if not continuity or not continuity['allowed']:
            raise TimeoutError('Medicion base vencida o ausente sin continuidad fiable')
        from continuidad_medicion import degraded_reserve
        age = max(continuity.get('source_age', 0), now - continuity['last_wall'])
        if age > continuity['policy']['max_missing_s']:
            raise TimeoutError('Tolerancia de continuidad agotada')
        reserve, _ = degraded_reserve(continuity['reserve'], age, continuity['horizon'], continuity['policy'])
        if (targets_kw > continuity['authorized'] + .002 or
                continuity['base'] + reserve + extra_kw + targets_kw > capacity_kw + .002):
            raise RuntimeError('Continuidad agota margen durante confirmacion; recalcular')
        return
    if latest['source_sequence'] <= sample['source_sequence']:
        return
    p = latest.get('p')
    if p is None or not math.isfinite(p) or p < 0 or latest['quality'] not in ('observada', 'synthetic', 'synthetic_surge'):
        raise RuntimeError('Nueva medicion base invalida durante confirmacion')
    if now - latest['received_monotonic'] > max_age_s:
        raise TimeoutError('Ultima medicion base vencida')
    if p + targets_kw + minimum_reserve_kw + extra_kw > capacity_kw + .002:
        raise RuntimeError('Nueva demanda base agota margen durante confirmacion; recalcular desde cero')
