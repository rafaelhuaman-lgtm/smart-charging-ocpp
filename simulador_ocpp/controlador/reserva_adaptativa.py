"""Margen explicable: perfil esperado, sesgo reciente y subidas causales."""
from collections import deque
import math


class ReservaAdaptativa:
    def __init__(self, reference, recent_s=1800, minimum_kw=1, uncertainty_kw=.5):
        values = [recent_s, minimum_kw, uncertainty_kw]
        if any(not math.isfinite(x) for x in values) or recent_s < reference.horizon or min(values[1:]) < 0:
            raise ValueError('Parametros de reserva invalidos')
        self.reference = reference
        self.interval_s = getattr(reference,'interval_s',10)
        self.recent_s = recent_s
        self.minimum = minimum_kw
        self.uncertainty = uncertainty_kw
        self.samples = deque()
        self.ramps = deque()
        self.last = None

    def reset_recent(self):
        self.samples.clear()
        self.ramps.clear()

    def update(self, t, p):
        if t <= self.reference.end:
            raise ValueError('Fuga temporal: la evaluacion debe comenzar despues de toda la referencia')
        if not math.isfinite(p) or p < 0 or (self.last is not None and t <= self.last):
            raise ValueError('Medicion invalida o tiempo no creciente')
        if self.last is not None and t - self.last != self.interval_s:
            self.reset_recent()
        self.last = t
        expected = self.reference.expected(t)
        residual = p - expected
        self.samples.append((t, p, residual))
        while self.samples and self.samples[0][0] < t - self.recent_s:
            self.samples.popleft()
        bias = sum(x[2] for x in self.samples) / len(self.samples)
        horizon = self.reference.horizon
        window = [x for x in self.samples if x[0] >= t - horizon]
        if window and t - window[0][0] == horizon:
            rise = max(0, max(x[1] for x in window) - window[0][1])
            residual_rise = max(0, max(x[2] for x in window) - window[0][2])
            self.ramps.append((t, rise, residual_rise))
        while self.ramps and self.ramps[0][0] <= t - self.recent_s:
            self.ramps.popleft()
        recent_rise = max((x[1] for x in self.ramps), default=0)
        recent_error = max((x[2] for x in self.ramps), default=0)
        # Usar el perfil del pasado hacia delante NO consulta mediciones futuras.
        forecast = max(self.reference.expected(t + u) + bias for u in range(0, horizon + 1, self.interval_s))
        expected_rise = max(0, forecast - p)
        historical_error = self.reference.error_rise(t)
        reserve = max(self.minimum, recent_rise,
                      expected_rise + max(historical_error, recent_error)) + self.uncertainty
        return {'reference_base_kw': expected, 'base_kw': p, 'deviation_kw': residual,
                'recent_bias_kw': bias, 'reserve_formula': 'max_min_recent_predicted_residual_plus_extra_v2',
                'forecast_peak_kw': forecast, 'expected_rise_kw': expected_rise,
                'recent_rise_kw': recent_rise, 'recent_error_rise_kw': recent_error,
                'historical_error_rise_kw': historical_error, 'reserve_kw': reserve,
                'minimum_kw': self.minimum, 'uncertainty_kw': self.uncertainty,
                'recent_observed_s': t - self.samples[0][0],
                'recent_window_complete': t - self.samples[0][0] >= self.recent_s}
