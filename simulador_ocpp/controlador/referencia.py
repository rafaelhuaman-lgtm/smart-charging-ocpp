"""Referencia estacional: perfil de cada fecha del año, sin mezclar semestres."""
import json
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo
from datos_control import rows, digest, write_json


class ReferenciaHistorica:
    def __init__(self,model,offset):
        self.model=model
        self.offset=offset
        self.end=model['last_timestamp']
        self.horizon=model['horizon_s']
        self.interval_s=model.get('interval_s',10)
        self.zone=ZoneInfo(model.get('timezone','America/New_York'))

    def historical_expected(self,t):
        x=(t-self.model['first_timestamp'])/self.model.get('profile_interval_s',900)
        x=max(0,min(len(self.model['profile'])-1,x))
        i=int(x)
        a=self.model['profile'][i]
        b=self.model['profile'][min(i+1,len(self.model['profile'])-1)]
        if a is None or b is None:
            raise ValueError('Franja historica sin mediciones suficientes')
        return a+(b-a)*(x-i)

    def expected(self,t):
        return self.historical_expected(t-self.offset)

    def key(self,t):
        dt=datetime.fromtimestamp(t,self.zone)
        return f'{dt.month}:{dt.hour}'

    def error_rise(self,t):
        return self.model['error_rise'].get(self.key(t-self.offset),self.model['global_error_rise'])

    def calendar_timestamp(self, t, operation_timezone):
        """Mismo mes/dia/hora local en el ano de referencia; NO misma UTC.

        Febrero 29 usa febrero 28 cuando el historico no es bisiesto. Horas
        locales inexistentes o ambiguas se rechazan: no elegir silenciosamente.
        """
        current = datetime.fromtimestamp(t, ZoneInfo(operation_timezone))
        year = datetime.fromtimestamp(self.model['first_timestamp'], self.zone).year
        try:
            naive = current.replace(year=year, tzinfo=None)
        except ValueError:
            if current.month != 2 or current.day != 29:
                raise
            naive = current.replace(year=year, day=28, tzinfo=None)
        a, b = naive.replace(tzinfo=self.zone, fold=0), naive.replace(tzinfo=self.zone, fold=1)
        if a.utcoffset() != b.utcoffset() or datetime.fromtimestamp(a.timestamp(), self.zone).replace(tzinfo=None) != naive:
            raise ValueError('Hora historica ambigua o inexistente por cambio horario')
        stamp = a.timestamp()
        if not self.model['first_timestamp'] <= stamp <= self.end:
            raise ValueError('Calendario fuera de cobertura historica')
        return stamp

    @classmethod
    def fit(cls,path,offset,horizon=40,cache=None,interval_s=10,timezone='UTC'):
        source_hash=digest(path)
        if cache and cache.exists():
            model=json.loads(cache.read_text(encoding='utf-8'))
            if model.get('version')==4 and model['source_sha256']==source_hash and model['horizon_s']==horizon and model.get('interval_s')==interval_s and model.get('timezone')==timezone:
                return cls(model,offset)
        sums,counts=[],[]
        first=last=None
        for row in rows(path):
            first=row['t'] if first is None else first
            last=row['t']; i=int((last-first)//max(900,interval_s))
            while len(sums)<=i: sums.append(0.);counts.append(0)
            if row['p'] is not None and row['quality']=='observada':
                sums[i]+=row['p'];counts[i]+=1
        model=dict(version=4,interval_s=interval_s,timezone=timezone,profile_interval_s=max(900,interval_s),source_sha256=source_hash,first_timestamp=first,last_timestamp=last,
            horizon_s=horizon,profile=[s/n if n else None for s,n in zip(sums,counts)],
            error_rise={},global_error_rise=0.,
            method='Perfil de cada cuarto de hora del año medido, interpolado; incertidumbre residual por mes y hora de origen')
        reference=cls(model,offset); window=deque();previous=None
        for row in rows(path):
            t,p=row['t'],row['p']
            if previous is not None and t-previous!=interval_s: window.clear()
            previous=t
            if p is None or row['quality']!='observada': window.clear();continue
            try: residual=p-reference.historical_expected(t)
            except ValueError: window.clear();continue
            window.append((t,residual))
            while window and window[0][0]<t-horizon: window.popleft()
            if window and t-window[0][0]==horizon:
                delta=max(0,max(v for _,v in window)-window[0][1])
                key=reference.key(window[0][0])
                model['error_rise'][key]=max(model['error_rise'].get(key,0),delta)
                model['global_error_rise']=max(model['global_error_rise'],delta)
        if cache: write_json(cache,model)
        return reference


def load_reference(folder,horizon=40):
    manifest=json.loads((folder/'escenario.json').read_text(encoding='utf-8'))
    ref=folder/'referencia.csv';current=folder/'consumo_simulado.csv'
    if digest(ref)!=manifest['reference_sha256'] or digest(current)!=manifest['current_sha256']:
        raise ValueError('CSV alterado respecto al manifiesto del escenario; no se puede reproducir con confianza')
    interval=manifest['interval_s']
    if horizon<interval or horizon%interval:
        raise ValueError('Horizonte debe ser multiplo del intervalo de origen y no menor a este; no se inventan mediciones de mayor frecuencia')
    return ReferenciaHistorica.fit(ref,manifest['offset_s'],horizon,folder/f'perfil_{horizon}s.json',interval,manifest['timezone']),manifest


class ReferenciaCalendario:
    """Vista por calendario para reloj actual; conserva el historico original."""
    def __init__(self, reference, operation_timezone):
        self.original = reference
        self.operation_timezone = operation_timezone
        ZoneInfo(operation_timezone)
        self.model, self.end = reference.model, reference.end
        self.horizon, self.interval_s = reference.horizon, reference.interval_s

    def mapped_timestamp(self, t):
        return self.original.calendar_timestamp(t, self.operation_timezone)

    def expected(self, t):
        return self.original.historical_expected(self.mapped_timestamp(t))

    def error_rise(self, t):
        return self.model['error_rise'].get(self.original.key(self.mapped_timestamp(t)), self.model['global_error_rise'])
