"""Repeticion explicita de un tramo sintetico; no genera nuevas mediciones reales."""
import math


def parse_duration(value):
    if value is None:
        return None
    duration = float(value)
    if not math.isfinite(duration) or duration < 60 or duration > 86400 or duration % 10:
        raise ValueError('duration_s: null o multiplo de 10 entre 60 y 86400')
    return duration


class ReferenciaRepetida:
    def __init__(self, reference, start, period):
        self.original, self.start, self.period = reference, start, period
        self.end, self.horizon = reference.end, reference.horizon
        self.interval_s = reference.interval_s

    def mapped(self, t):
        # El calentamiento previo conserva su correspondencia original.
        return t if t < self.start else self.start + (t-self.start) % self.period

    def expected(self, t):
        return self.original.expected(self.mapped(t))

    def error_rise(self, t):
        return self.original.error_rise(self.mapped(t))


def repetir_tramo(source, start, period=86400, interval=10):
    """Valida un dia completo antes de publicarlo y conserva calidad y origen."""
    block = []
    for row in source:
        if row['t'] < start:
            continue
        if row['t'] >= start + period:
            break
        if row['t'] != start + len(block)*interval:
            raise ValueError('Tramo continuo con huecos de timestamps; no se rellenan')
        block.append(dict(row))
    if len(block)*interval != period:
        raise ValueError('No hay un tramo completo para la repeticion continua')
    repetition = 0
    while True:
        for row in block:
            yield dict(row, t=row['t']+repetition*period,
                       replay_original_timestamp=row['t'], replay_iteration=repetition)
        repetition += 1
