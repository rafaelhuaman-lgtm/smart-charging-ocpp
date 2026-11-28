"""Variantes SOLO para ensayos; no cambia la reserva de operacion."""
from reserva_adaptativa import ReservaAdaptativa


def variants(historical_fixed):
    return {'completa': None, 'sin_historico': None, 'sin_reciente': None,
            'fija_1_5': 1.5, 'fija_3': 3.,
            'fija_6': 6., 'fija_9': 9., 'fija_max_historico': historical_fixed}


def value(state, method, fixed=None):
    floor=state['minimum_kw']; extra=state['uncertainty_kw']
    if method.startswith('fija_'):
        return fixed
    if method=='completa': return state['reserve_kw']
    if method=='sin_historico':
        # Quitar TODA dependencia del perfil: prevista, residual y sesgo.
        return max(floor,state['recent_rise_kw'])+extra
    if method=='sin_reciente':
        # Perfil historico sin corregir por sesgo ni subidas recientes.
        predicted=max(0,state['forecast_peak_kw']-state['recent_bias_kw']-state['base_kw'])
        return max(floor,predicted+state['historical_error_rise_kw'])+extra
    raise ValueError('Variante desconocida: '+method)


class ExperimentalReserve(ReservaAdaptativa):
    def __init__(self, reference, method, fixed=None, **kwargs):
        super().__init__(reference,**kwargs)
        self.method=method;self.fixed=fixed

    def update(self,t,p):
        state=super().update(t,p)
        state['reserve_full_counterfactual_kw']=state['reserve_kw']
        state['reserve_kw']=value(state,self.method,self.fixed)
        state['reserve_method']=self.method
        return state
