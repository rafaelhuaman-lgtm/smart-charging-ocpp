"""Adaptador HTTP de laboratorio, formularios de SteVe autenticados con CSRF.
La API REST instalada no ofrece CRUD de perfiles. No altera SQL ni guarda claves.
"""
import csv,html,http.cookiejar,io,os,re,time
from pathlib import Path
from urllib.request import build_opener,HTTPCookieProcessor,Request,ProxyHandler
from urllib.parse import urlencode,urlsplit

def plain(text):
    return html.unescape(re.sub('<[^>]+>',' ',text))

class SteveAdapter:
    def __init__(self,base_url=None,properties=None,timeout=8):
        self.base_url=(base_url or os.environ.get('STEVE_URL','http://127.0.0.1:8180/steve')).rstrip('/');self.timeout=timeout;p={}
        properties=Path(properties or Path(__file__).parents[2]/'src/main/resources/application-docker.properties')
        for line in properties.read_text().splitlines():
            if '=' in line and not line.lstrip().startswith('#'):
                k,v=line.split('=',1);p[k.strip()]=v.strip()
        self.user=os.environ.get('STEVE_USER',p.get('auth.user',''))
        self.password=os.environ.get('STEVE_PASSWORD',p.get('auth.password',''))
        local=urlsplit(self.base_url).hostname in ('127.0.0.1','localhost','::1')
        self.opener=build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()), *([ProxyHandler({})] if local else []))
        self.login()

    def request(self, path, data=None):
        url, page = self._request_once(path, data)
        signin = '/manager/signin'
        if urlsplit(path).path.endswith(signin) or not urlsplit(url).path.endswith(signin):
            return url, page
        if data is not None:
            raise RuntimeError('Sesion web expirada durante el envio; comprobar el resultado en SteVe')
        self.login()
        url, page = self._request_once(path)
        if urlsplit(url).path.endswith(signin):
            raise RuntimeError('Sesion web de SteVe no disponible tras autenticarse')
        return url, page

    def _request_once(self,path,data=None):
        url=path if path.startswith('http') else self.base_url+path
        body=urlencode(data,doseq=True).encode() if data is not None else None
        with self.opener.open(Request(url,data=body),timeout=self.timeout) as r:
            return r.url,r.read().decode('utf-8-sig')

    def csrf(self,page):
        token=re.search(r'name="_csrf"[^>]*value="([^"]+)"',page)
        if not token: raise RuntimeError('SteVe no devolvio token CSRF')
        return html.unescape(token.group(1))

    def login(self):
        _,page=self.request('/manager/signin')
        url,_=self.request('/manager/signin',{'username':self.user,'password':self.password,'_csrf':self.csrf(page)})
        if 'signin' in url: raise RuntimeError('Autenticacion rechazada. Revisar STEVE_USER/STEVE_PASSWORD.')

    def form(self,path,values):
        url,page=self.request(path)
        if 'signin' in url: raise RuntimeError('Sesion de SteVe expirada')
        return self.request(path,{**values,'_csrf':self.csrf(page)})

    def transactions(self):
        url,text=self.request('/manager/transactions/query?type=ACTIVE&returnCSV=true')
        if 'signin' in url or not text.startswith('transaction_pk,'): raise RuntimeError('Transacciones no disponibles')
        return list(csv.DictReader(io.StringIO(text)))

    def readings(self,transaction):
        url,text=self.request(f'/manager/transactions/details/{int(transaction)}/meterValues.csv?energyValuesOnly=false')
        if 'signin' in url or '<html' in text.lower(): raise RuntimeError('Mediciones no disponibles')
        return list(csv.DictReader(io.StringIO(text)))

    def connected_stations(self):
        _, page = self.request('/manager/operations/v1.6/RemoteStartTransaction')
        selector = re.search(r'<select\b[^>]*\bname="chargePointSelectList"[^>]*>(.*?)</select>',page,re.S)
        if not selector:
            raise RuntimeError('No se pudo consultar equipos conectados en SteVe')
        values = re.findall(r'<option[^>]*value="([^"]+)"',selector.group(1))
        return {html.unescape(v).split(';')[1] for v in values if len(v.split(';')) >= 2}

    def operation(self,name,values,wait_s=6):
        path='/manager/operations/v1.6/'+name
        url,page=self.request(path)
        box=values['chargeBoxIdList']
        selector=re.search(r'<select\b[^>]*\bname="chargePointSelectList"[^>]*>(.*?)</select>',page,re.S)
        if not selector:
            raise RuntimeError('SteVe no devolvio el selector de equipos de '+name)
        options=[html.unescape(v) for v in re.findall(r'<option[^>]*value="([^"]+)"',selector.group(1))]
        selected=next((v for v in options if len(v.split(';'))>=2 and v.split(';')[1]==box),None)
        if selected is None: raise ConnectionError('EVSE no disponible en SteVe: '+box)
        fields={k:v for k,v in values.items() if k!='chargeBoxIdList'}
        fields['chargePointSelectList']=selected
        url,page=self.request(path,{**fields,'_csrf':self.csrf(page)})
        if '/tasks/' not in url: raise RuntimeError('Operacion rechazada: '+plain(page)[-1200:])
        deadline=time.monotonic()+wait_s
        while True:
            body=plain(page)
            if re.search(r'\bAccepted\b',body): return {'status':'Accepted','task_url':url}
            if re.search(r'\b(Rejected|NotSupported|Unknown)\b',body): raise RuntimeError('OCPP rechazado: '+url)
            if time.monotonic()>=deadline: raise TimeoutError('Sin respuesta OCPP: '+url)
            time.sleep(.15);_,page=self.request(url)

    def start(self,box,tag,connector=1):
        return self.operation('RemoteStartTransaction',{'chargeBoxIdList':box,'connectorId':connector,'idTag':tag})

    def stop(self,box,transaction):
        return self.operation('RemoteStopTransaction',{'chargeBoxIdList':box,'transactionId':int(transaction)})
