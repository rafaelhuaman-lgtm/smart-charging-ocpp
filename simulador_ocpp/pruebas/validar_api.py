"""Comprueba contrato y permisos sin enviar una orden valida a un EVSE."""
import json
from pathlib import Path
from urllib.request import Request
from urllib.error import HTTPError
from steve_api import SteveApiAdapter
from datos_control import ROOT, write_json


def main():
    api = SteveApiAdapter()
    evidence = {'transport': api.transport, 'capabilities': api.request('/api/v1/smart-charging/capabilities')}
    tests = [
        ('unauthenticated', '/api/v1/smart-charging/capabilities', None, False, (401,)),
        ('admin_scope_denied', '/api/v1/ocppTags', None, True, (403,)),
        ('remote_start_denied', '/api/v1/operations/RemoteStartTransaction', {}, True, (403,)),
        ('negative_limit_rejected', '/api/v1/smart-charging/limits',
         {'chargeBoxId':'EVSE_01','connectorId':1,'transactionId':1,'limitKw':-1}, True, (400,)),
        ('invalid_connector_rejected', '/api/v1/smart-charging/limits',
         {'chargeBoxId':'EVSE_01','connectorId':0,'transactionId':1,'limitKw':0}, True, (400,)),
        ('unknown_transaction_rejected', '/api/v1/smart-charging/limits',
         {'chargeBoxId':'EVSE_01','connectorId':1,'transactionId':2147483647,'limitKw':0}, True, (400,)),
    ]
    for name, path, payload, authenticated, expected in tests:
        headers = {'Content-Type':'application/json'}
        if authenticated: headers['Authorization']=api.authorization
        req=Request(api.base_url+path,data=json.dumps(payload).encode() if payload is not None else None,headers=headers)
        try:
            with api.opener.open(req,timeout=8) as response: code=response.status
        except HTTPError as exc:
            code=exc.code
        assert code in expected, f'{name}: HTTP {code}, esperado {expected}'
        evidence[name]={'http_status':code,'passed':True}
        print(name,code,'OK')
    evidence['transaction_read_allowed']=isinstance(api.transactions(),list)
    write_json(ROOT/'registros'/'validacion_api.json',evidence)
    print('Contrato y restricciones de acceso comprobados; no se enviaron limites validos.')


if __name__=='__main__':main()
