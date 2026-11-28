"""Versioned JSON transport for the control loop. No HTML fallback or automatic POST retry."""
import base64
import json
import math
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SteveApiAdapter:
    transport = 'steve-json-v1'

    def __init__(self, base_url=None, timeout=8, credentials=None):
        self.base_url = (base_url or os.environ.get('STEVE_URL', 'http://127.0.0.1:8180/steve')).rstrip('/')
        parsed = urlsplit(self.base_url)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError('URL de SteVe invalida')
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            raise ValueError('Se requiere URL HTTP(S) de SteVe')
        local = parsed.hostname in ('127.0.0.1', 'localhost', '::1')
        if parsed.scheme == 'http' and not local:
            raise ValueError('La API requiere HTTPS fuera del computador local')
        path = Path(credentials or Path(__file__).resolve().parents[2] / '.secrets' / 'smc-api.json')
        saved = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        user = os.environ.get('STEVE_API_USER', saved.get('username', ''))
        secret = os.environ.get('STEVE_API_PASSWORD', saved.get('password', ''))
        if not user or not secret:
            raise RuntimeError('Faltan credenciales API. Configurar STEVE_API_USER y STEVE_API_PASSWORD; no se usa la clave web.')
        self.authorization = 'Basic ' + base64.b64encode((user + ':' + secret).encode()).decode()
        self.timeout = timeout
        self.opener = build_opener(NoRedirect(), *([ProxyHandler({})] if local else []))
        capabilities = self.request('/api/v1/smart-charging/capabilities')
        if capabilities.get('contractVersion') != 1 or capabilities.get('unit') != 'kW':
            raise RuntimeError('Contrato Smart Charging incompatible')

    def request(self, path, payload=None):
        if not path.startswith('/api/v1/') or '://' in path:
            raise ValueError('Solo se permiten rutas de la API configurada')
        body = json.dumps(payload, allow_nan=False).encode() if payload is not None else None
        request = Request(self.base_url + path, data=body, headers={
            'Authorization': self.authorization, 'Accept': 'application/json', 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=max(self.timeout,8) if payload is not None else self.timeout) as response:
                if response.headers.get_content_type() != 'application/json':
                    raise RuntimeError('SteVe no devolvio JSON; no se interpreta HTML como respuesta de control')
                return json.loads(response.read())
        except HTTPError as exc:
            # Do not expose credentials, cookies, arbitrary HTML or server stack traces.
            raise RuntimeError(f'API SteVe HTTP {exc.code}: {path}; orden no confirmada') from None

    def transactions(self):
        rows = self.request('/api/v1/transactions?type=ACTIVE')
        if not isinstance(rows, list):
            raise RuntimeError('Respuesta de transacciones invalida')
        return [{'transaction_pk': str(r['id']), 'charge_box_id': r['chargeBoxId'],
                 'evse_id': str(r['connectorId']), 'id_tag': r['ocppIdTag'],
                 'start_timestamp': r['startTimestamp'], 'start_value': r['startValue'],
                 'stop_timestamp': r.get('stopTimestamp'), 'stop_value': r.get('stopValue')}
                for r in rows]

    def transaction_details(self, transaction):
        details = self.request(f'/api/v1/transactions/{int(transaction)}?energyValuesOnly=false')
        if not isinstance(details, dict) or not isinstance(details.get('transaction'), dict):
            raise RuntimeError('Detalle de transaccion invalido')
        return details

    def readings(self, transaction):
        return self.request(f'/api/v1/transactions/{int(transaction)}?energyValuesOnly=false')['values']

    def set_limit(self, box, transaction, kw, connector=1):
        if not math.isfinite(kw) or not 0 <= kw <= 1000 or connector < 1 or int(transaction) < 1:
            raise ValueError('Orden de potencia invalida')
        reply = self.request('/api/v1/smart-charging/limits', {
            'chargeBoxId': box, 'connectorId': connector, 'transactionId': int(transaction), 'limitKw': round(kw,4)})
        if not reply.get('taskFinished'):
            raise TimeoutError(f'Respuesta OCPP incompleta (task_id={reply.get("taskId")}, equipo={box}): '
                               'aplicacion desconocida; no se reintenta automaticamente')
        successes = reply.get('successResponses', [])
        if reply.get('errorResponses') or reply.get('exceptions') or len(successes) != 1:
            raise RuntimeError('Error OCPP al aplicar limite; revisar estado y telemetria')
        result = successes[0]
        if result.get('chargeBoxId') != box or str(result.get('response')).upper() != 'ACCEPTED':
            raise RuntimeError('El EVSE rechazo el limite o la respuesta no corresponde al equipo')
        return {'status': 'Accepted', 'task_id': reply['taskId'], 'transport': self.transport,
                'task_url': self.base_url + '/manager/operations/tasks/' + str(reply['taskId']),
                'confirmation': 'OCPP response only; MeterValues still required'}
