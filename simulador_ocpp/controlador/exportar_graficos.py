"""Copia autonoma del panel: datos incrustados, sin servidor ni conexion a SteVe."""
import json
from datos_control import ROOT
from ocupacion import load_occupancy


def guardar_graficos(folder,view):
    view = dict(view, occupancy=load_occupancy(folder))
    template=(ROOT/'interfaz'/'panel.html').read_text(encoding='utf-8')
    template=template.replace('<script src="/consumo_panel.js"></script>',
        '<script>'+(ROOT/'interfaz'/'consumo_panel.js').read_text(encoding='utf-8')+'</script>')
    payload=json.dumps(view,ensure_ascii=False,allow_nan=False).replace('<','\\u003c')
    html=template.replace('<script>','<script>window.SAVED_RUN='+payload+';</script>\n<script>',1)
    (folder/'graficos.html').write_text(html,encoding='utf-8')
