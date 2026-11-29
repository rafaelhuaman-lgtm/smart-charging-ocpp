"""Importacion explicita y reproducible de tablas Excel/CSV de potencia activa."""
import argparse
import csv
import json
import math
import re
import shutil
import sqlite3
import tempfile
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from zoneinfo import ZoneInfo
from datos_control import INPUTS, digest, iso, write_json


def normalized(value):
    return re.sub(r'[^a-z0-9]+','_',unicodedata.normalize('NFKD',str(value)).encode('ascii','ignore').decode().lower()).strip('_')


def table(path, sheet=None, header_row=1, delimiter=None):
    """Cerrar el generador tambien cierra el libro; no recalcula formulas de Excel."""
    suffix=path.suffix.lower()
    if suffix in ('.xlsx','.xlsm'):
        import openpyxl
        book=openpyxl.load_workbook(path,read_only=True,data_only=True)
        try:
            if sheet is None and len(book.sheetnames)!=1:
                raise ValueError('Elige --sheet: '+', '.join(book.sheetnames))
            page=book[sheet or book.sheetnames[0]]
            yield from page.iter_rows(min_row=header_row,values_only=True)
        finally: book.close()
    elif suffix=='.xls':
        import xlrd
        book=xlrd.open_workbook(path,on_demand=True)
        try:
            if sheet is None and book.nsheets!=1: raise ValueError('Elige --sheet: '+', '.join(book.sheet_names()))
            page=book.sheet_by_name(sheet) if sheet else book.sheet_by_index(0)
            for i in range(header_row-1,page.nrows):
                yield [xlrd.xldate_as_datetime(c.value,book.datemode) if c.ctype==xlrd.XL_CELL_DATE else c.value for c in page.row(i)]
        finally: book.release_resources()
    elif suffix in ('.csv','.tsv','.txt'):
        with path.open(encoding='utf-8-sig',newline='') as stream:
            sample=stream.read(8192);stream.seek(0)
            sep=delimiter or ('\t' if suffix=='.tsv' else csv.Sniffer().sniff(sample,delimiters=';,\t').delimiter)
            yield from islice(csv.reader(stream,delimiter=sep),header_row-1,None)
    else:
        raise ValueError('Formato admitido: .xlsx, .xlsm, .xls, .csv o .tsv; no PDF ni tablas en imagen')


def choose(headers,time_column=None,power_columns=None,unit=None):
    names=[str(h or '').strip() for h in headers];keys=[normalized(h) for h in names]
    if len(set(n for n in names if n))!=len([n for n in names if n]): raise ValueError('Encabezados duplicados: renombrarlos en el origen')
    if time_column is None:
        candidates=[names[i] for i,k in enumerate(keys) if k in ('timestamp_utc','timestamp','datetime','fecha_hora','fecha','date_time','date','time')]
        if len(candidates)!=1: raise ValueError('Indica --time-column con la columna de fecha y hora')
        time_column=candidates[0]
    if power_columns is None:
        exact=[names[i] for i,k in enumerate(keys) if k=='p_installation_kw']
        candidates=exact or [names[i] for i,k in enumerate(keys) if any(w in k for w in ('potencia','power','consumo','demanda')) and not any(w in k for w in ('kwh','energia','energy','reactive','reactiva','apparent','aparente'))]
        if len(candidates)!=1: raise ValueError('Indica --power-columns; no se suman medidores o subtotales automaticamente')
        power_columns=candidates
    if any(n not in names for n in [time_column,*power_columns]): raise ValueError('Columna inexistente. Disponibles: '+', '.join(names))
    if len(set(power_columns))!=len(power_columns): raise ValueError('Columna de potencia repetida')
    units=[]
    for name in power_columns:
        k=normalized(name)
        if any(x in k for x in ('kwh','mwh','energia','energy','kvar','kva','reactiva','reactive','aparente','apparent')):
            raise ValueError('Se requiere potencia ACTIVA W/kW/MW, no energia, reactiva o aparente: '+name)
        found=re.findall(r'(?:^|_)(mw|kw|w)(?:_|$)',k)
        declared=unit.lower() if unit else None
        if found and declared and found[-1]!=declared: raise ValueError('Unidad indicada contradice el encabezado: '+name)
        u=declared or (found[-1] if found else None)
        if u not in ('w','kw','mw'): raise ValueError('Indica --unit W, kW o MW; no se infiere por la magnitud')
        units.append(u)
    return names.index(time_column),[names.index(n) for n in power_columns],units,time_column,power_columns


def parse_time(value,zone=None,date_format=None):
    if isinstance(value,datetime): dt=value
    elif isinstance(value,str):
        try: dt=datetime.strptime(value.strip(),date_format) if date_format else datetime.fromisoformat(value.strip().replace('Z','+00:00'))
        except ValueError as exc: raise ValueError('Fecha ambigua/invalida; usa --date-format o fechas ISO: '+value) from exc
    else: raise ValueError('Fecha debe ser celda Excel de fecha o texto; no se adivina el significado de numeros')
    if dt.tzinfo is None:
        if not zone: raise ValueError('Fechas sin zona: indica --timezone, por ejemplo America/Santiago')
        z=ZoneInfo(zone);a=dt.replace(tzinfo=z,fold=0);b=dt.replace(tzinfo=z,fold=1)
        if a.utcoffset()!=b.utcoffset() or a.astimezone(timezone.utc).astimezone(z).replace(tzinfo=None)!=dt:
            raise ValueError('Hora ambigua/inexistente por cambio horario: usa timestamps con offset explicito')
        dt=a
    t=dt.timestamp()
    if not math.isfinite(t) or t!=int(t): raise ValueError('Se requieren timestamps con segundos enteros')
    return int(t)


def number(value,decimal='.'):
    if value is None or str(value).strip() in ('','NA','N/A','nan','NaN'): return None
    if isinstance(value,bool): raise ValueError('Potencia booleana no valida')
    if isinstance(value,str):
        value=value.strip()
        if decimal==',': value=value.replace(',','.')
        # No se adivinan separadores de miles.
    try: n=float(value)
    except (ValueError,TypeError) as exc: raise ValueError('Potencia no numerica; revisa decimal, unidades y formulas sin valor guardado') from exc
    if not math.isfinite(n) or n<0: raise ValueError('Potencia negativa o no finita; exportacion/generacion requiere otro modelo')
    return n


def normalize_source(path,destination,options):
    iterator=table(path,options.get('sheet'),options.get('header_row',1),options.get('delimiter'))
    database=destination.with_suffix('.sqlite')
    connection=sqlite3.connect(database)
    try:
        connection.execute('CREATE TABLE readings(t INTEGER PRIMARY KEY,p REAL)')
        headers=next(iterator)
        ti,pi,units,time_name,power_names=choose(headers,options.get('time_column'),options.get('power_columns'),options.get('unit'))
        qi=next((i for i,n in enumerate(headers) if normalized(n)=='quality'),None)
        zone=options.get('timezone') or ('UTC' if normalized(time_name)=='timestamp_utc' else None)
        imported=0
        for line,row in enumerate(iterator,options.get('header_row',1)+1):
            if not any(v is not None and str(v).strip() for v in row): continue
            try:
                t=parse_time(row[ti],zone,options.get('date_format'))
                values=[number(row[i] if i<len(row) else None,options.get('decimal','.')) for i in pi]
                p=None if any(v is None for v in values) else sum(v*{'w':.001,'kw':1,'mw':1000}[u] for v,u in zip(values,units))
                if p is not None and not math.isfinite(p): raise ValueError('Potencia agregada fuera de rango')
                if qi is not None and qi<len(row) and row[qi] not in (None,'','observada','observed','valid','ok'): p=None
                connection.execute('INSERT INTO readings VALUES (?,?)',(t,p));imported+=1
            except (ValueError,IndexError,sqlite3.IntegrityError) as exc: raise ValueError(f'Fila {line}: {exc}. Fechas duplicadas se rechazan.') from exc
        connection.commit()
        if imported<2: raise ValueError('Se necesitan al menos dos mediciones fechadas')
        if connection.execute('SELECT count(p) FROM readings').fetchone()[0]<2:
            raise ValueError('No hay al menos dos potencias validas; comprueba formulas sin valores guardados o columnas vacias')
        deltas=Counter();previous=None
        for (t,) in connection.execute('SELECT t FROM readings ORDER BY t'):
            if previous is not None: deltas[t-previous]+=1
            previous=t
        step=options.get('interval_s') or min(deltas)
        if not isinstance(step,int) or step<1 or any(d%step for d in deltas): raise ValueError('Muestreo irregular: indica --interval-s compatible; no se interpola ni inventa detalle')
        first,last=connection.execute('SELECT min(t),max(t) FROM readings').fetchone()
        total=(last-first)//step+1
        if total>20_000_000 or total>max(imported*20,10000): raise ValueError('Demasiados huecos al normalizar; revisa intervalo y fechas')
        missing=0;next_t=first
        with destination.open('w',encoding='utf-8',newline='') as f:
            writer=csv.writer(f,delimiter=';');writer.writerow(['timestamp_utc','p_installation_kw','quality'])
            for t,p in connection.execute('SELECT t,p FROM readings ORDER BY t'):
                while next_t<t:
                    writer.writerow([iso(next_t),'','missing']);missing+=1;next_t+=step
                writer.writerow([iso(t),'' if p is None else p,'missing' if p is None else 'observada'])
                missing+=p is None;next_t+=step
        return dict(interval_s=step,timezone=zone or 'UTC',rows=total,source_rows=imported,missing=missing,
            time_column=time_name,power_columns=power_names,units=units,aggregation='sum' if len(pi)>1 else 'single',
            first_timestamp=first,last_timestamp=last)
    finally:
        iterator.close();connection.close();database.unlink(missing_ok=True)


def prepare(source,options=None,parameters=None):
    from escenarios import DEFAULT, generate_scenario
    from referencia import ReferenciaHistorica
    source=Path(source).resolve();options=options or {};parameters=parameters or DEFAULT
    if not source.is_file(): raise ValueError('Archivo de referencia inexistente: '+str(source))
    current=INPUTS/'actual';selected=INPUTS/'fuente_activa.json'
    if source.is_relative_to(current.resolve()): raise ValueError('El origen debe estar fuera de datos/actual: esa carpeta contiene derivados')
    signature=dict(path=str(source),sha256=digest(source),options=options,parameters=parameters,importer_version=1)
    if selected.exists() and current.exists() and json.loads(selected.read_text(encoding='utf-8'))==signature:
        print('Referencia sin cambios; se reutilizan CSV y perfil.',flush=True);return current
    INPUTS.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='.importacion_',dir=INPUTS))
    try:
        normalized_csv=stage/'entrada_normalizada.csv'
        info=normalize_source(source,normalized_csv,options)
        print('Referencia normalizada:',info['rows'],'filas; intervalo',info['interval_s'],'s',flush=True)
        generate_scenario(normalized_csv,stage,parameters,info['interval_s'],info['timezone'])
        manifest_path=stage/'escenario.json';manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
        manifest.update(source=str(source),source_sha256=signature['sha256'],import_information=info)
        write_json(manifest_path,manifest);write_json(stage/'importacion.json',signature|{'detected':info})
        horizon=math.ceil(40/info['interval_s'])*info['interval_s']
        ReferenciaHistorica.fit(stage/'referencia.csv',manifest['offset_s'],horizon,stage/f'perfil_{horizon}s.json',info['interval_s'],info['timezone'])
        if digest(source)!=signature['sha256']: raise ValueError('El origen cambio durante la importacion. Guarda el archivo y vuelve a importar.')
        normalized_csv.unlink()
        # Publicar solo despues de validar todos los derivados; rollback ante error.
        old=INPUTS/'.reemplazo_actual'
        if old.exists(): raise ValueError('Existe una sustitucion interrumpida; revisar datos/.reemplazo_actual antes de continuar')
        if current.exists(): current.rename(old)
        try: stage.rename(current)
        except Exception:
            if old.exists(): old.rename(current)
            raise
        write_json(selected,signature)
        if old.exists() and old.resolve().parent==INPUTS.resolve(): shutil.rmtree(old)
        print('Escenario y perfil actualizados:',current,flush=True)
        return current
    finally:
        if stage.exists() and stage.resolve().parent==INPUTS.resolve() and stage.name.startswith('.importacion_'): shutil.rmtree(stage)


def refresh_active():
    selected=INPUTS/'fuente_activa.json'
    if not selected.exists(): raise ValueError('Primero importa una referencia: python ejecutar.py importar --archivo RUTA')
    config=json.loads(selected.read_text(encoding='utf-8'))
    if config.get('mode') == 'snapshot':
        # A portable frozen dataset has no dependency on the original OneDrive file.
        from restaurar_datos import inside
        if config.get('version') != 1 or not config.get('files'):
            raise ValueError('Referencia portable incompleta')
        current = inside(INPUTS, config['folder'])
        for name, expected in config['files'].items():
            path = inside(current, name)
            if not path.is_file() or digest(path) != expected:
                raise ValueError('Entrada portable ausente o alterada: ' + name)
        return current
    return prepare(config['path'],config['options'],config['parameters'])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--archivo',type=Path,required=True)
    p.add_argument('--sheet');p.add_argument('--header-row',type=int,default=1)
    p.add_argument('--time-column');p.add_argument('--power-columns',nargs='+')
    p.add_argument('--unit',choices=['W','kW','MW']);p.add_argument('--timezone')
    p.add_argument('--date-format');p.add_argument('--interval-s',type=int)
    p.add_argument('--decimal',choices=['.',','],default='.')
    p.add_argument('--delimiter');p.add_argument('--config',type=Path)
    a=p.parse_args()
    if a.header_row<1: p.error('--header-row debe ser positivo')
    from escenarios import DEFAULT
    params=DEFAULT|(json.loads(a.config.read_text(encoding='utf-8-sig')) if a.config else {})
    options={k:v for k,v in vars(a).items() if k not in ('archivo','config') and v is not None}
    try: prepare(a.archivo,options,params)
    except (ValueError,KeyError,OSError) as exc: p.error(str(exc))


if __name__=='__main__': main()
