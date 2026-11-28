"""Exporta el perfil historico activo completo, sin modificar sus promedios."""
import json
import math
from pathlib import Path
from datos_control import ROOT, digest, write_json
from importar_referencia import refresh_active
from referencia import load_reference


def payload(model):
    values=model['profile']
    valid=[v for v in values if v is not None]
    if not valid or any(not math.isfinite(v) or v<0 for v in valid):
        raise ValueError('Perfil sin valores validos')
    return dict(first=model['first_timestamp'],last=model['last_timestamp'],
        interval=model['profile_interval_s'],timezone=model['timezone'],values=values,
        minimum=min(valid),maximum=max(valid),mean=sum(valid)/len(valid),missing=len(values)-len(valid),
        source_sha256=model['source_sha256'])


def main():
    folder=refresh_active()
    metadata=json.loads((folder/'escenario.json').read_text(encoding='utf-8'))
    interval=metadata['interval_s']
    horizon=math.ceil(40/interval)*interval
    reference,_=load_reference(folder,horizon)
    data=payload(reference.model)
    out=ROOT/'output/referencia'
    out.mkdir(parents=True,exist_ok=True)
    template=(ROOT/'interfaz/referencia.html').read_text(encoding='utf-8')
    text=template.replace('__PROFILE_DATA__',json.dumps(data,allow_nan=False).replace('<','\\u003c'))
    (out/'referencia.html').write_text(text,encoding='utf-8')
    write_json(out/'perfil_visualizado.json',data)
    write_json(out/'procedencia.json',dict(profile_file=str(folder/f'perfil_{horizon}s.json'),
        profile_sha256=digest(folder/f'perfil_{horizon}s.json'),source_sha256=data['source_sha256'],
        scenario_sha256=digest(folder/'escenario.json')))
    print('Referencia completa:',out/'referencia.html')
    print('Panel: http://127.0.0.1:8092/referencia')
    print(f"Bloques: {len(data['values'])}; intervalo: {data['interval']} s; sin datos: {data['missing']}")


if __name__=='__main__':main()
