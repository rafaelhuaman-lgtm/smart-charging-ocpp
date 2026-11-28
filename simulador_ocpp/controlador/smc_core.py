"""Decision independiente de SteVe: entrada observable, salida en kW."""
import math
from topologia import groups

def allocate(caps,budget,algorithm='uniforme',delivered=None,configs=None):
    ids=list(caps); out={i:0.0 for i in ids}; budget=float(budget)
    if not math.isfinite(budget) or any(not math.isfinite(v) or v<0 for v in caps.values()):
        raise ValueError('Limites invalidos')
    budget=max(0,budget)
    mapping, shared = groups(configs or {b:{'potencia_max_kw':max(p,1e-9)} for b,p in caps.items()})
    left={g:v['max_kw'] for g,v in shared.items()}
    counts={g:0 for g in shared}
    admitted=[]
    # Todos los metodos comparten la misma factibilidad fisica: cero o minimo.
    # FIFO determina el orden del excedente, despues de reservar los minimos.
    for b in ids:
        g=mapping[b]
        minimum=float((configs or {}).get(b,{}).get('potencia_min_kw',0))
        if not math.isfinite(minimum) or minimum < 0:
            raise ValueError('Minimo invalido')
        minimum=math.ceil(minimum*10000-1e-8)/10000
        if caps[b]>0 and caps[b]>=minimum and minimum<=min(budget,left[g])+1e-9 and counts[g]<shared[g]['slots']:
            admitted.append(b); counts[g]+=1
            out[b]=minimum; budget=max(0,budget-minimum); left[g]=max(0,left[g]-minimum)
    if algorithm=='fifo':
        for i in admitted:
            grant=min(caps[i]-out[i],budget,left[mapping[i]])
            out[i]+=grant; budget-=grant;left[mapping[i]]-=grant
        return {i:math.floor(p*10000+1e-8)/10000 for i,p in out.items()}
    if algorithm not in ['uniforme','equidad']: raise ValueError('Algoritmo desconocido')
    active=admitted; delivered=delivered or {}
    while active and budget>1e-9:
        weights={i:(1/(1+max(0,delivered.get(i,0)))) if algorithm=='equidad' else 1 for i in active}
        scale=min(budget/sum(weights.values()),min((caps[i]-out[i])/weights[i] for i in active))
        for g in shared:
            weight=sum(weights[i] for i in active if mapping[i]==g)
            if weight:scale=min(scale,left[g]/weight)
        for i in active:
            power=scale*weights[i];out[i]+=power;budget-=power
            left[mapping[i]]-=power
        active=[i for i in active if caps[i]-out[i]>1e-9 and left[mapping[i]]>1e-9]
    # Redondeo hacia abajo a la resolucion de 0.1 W del perfil, sin exceder presupuesto.
    return {i:math.floor(p*10000+1e-8)/10000 for i,p in out.items()}
