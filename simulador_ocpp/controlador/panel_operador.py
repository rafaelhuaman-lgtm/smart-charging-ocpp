"""Panel local de solo lectura. Sigue el ensayo actual sin mantener cargas activas."""
import argparse
import json
import shutil
import re
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from datos_control import ROOT
from ocupacion import load_occupancy
from diagnostico_panel import diagnostics
from reloj_panel import execution_rows

RESULTS = ROOT / 'resultados_integracion'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8092)
    args = parser.parse_args()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            try:
                if url.path == '/':
                    body = (ROOT / 'interfaz' / 'panel.html').read_bytes()
                    mime = 'text/html; charset=utf-8'
                elif url.path == '/comparacion':
                    pointer=json.loads((RESULTS/'comparacion_actual.json').read_text(encoding='utf-8'))
                    report=(RESULTS/pointer['folder']).resolve()
                    if report.parent != RESULTS.resolve():
                        self.send_error(400)
                        return
                    body=(report/'comparacion.html').read_bytes()
                    mime='text/html; charset=utf-8'
                elif url.path == '/consumo_panel.js':
                    body = (ROOT / 'interfaz' / 'consumo_panel.js').read_bytes()
                    mime = 'application/javascript; charset=utf-8'
                elif url.path in ('/tiempos','/reserva'):
                    body=(ROOT/'interfaz/diagnostico.html').read_bytes()
                    mime='text/html; charset=utf-8'
                elif url.path == '/diagnostico.js':
                    body=(ROOT/'interfaz/diagnostico.js').read_bytes()
                    mime='application/javascript; charset=utf-8'
                elif url.path == '/referencia':
                    from datos_control import digest
                    folder = ROOT/'output/referencia'
                    manifest = json.loads((folder/'procedencia.json').read_text(encoding='utf-8'))
                    if digest(Path(manifest['profile_file'])) != manifest['profile_sha256'] or digest(ROOT/'datos/actual/escenario.json') != manifest['scenario_sha256']:
                        self.send_error(409, 'Referencia modificada: ejecutar python ejecutar.py referencia')
                        return
                    body = (folder/'referencia.html').read_bytes()
                    mime = 'text/html; charset=utf-8'
                elif url.path == '/api/runs':
                    data = [p.name for p in sorted(RESULTS.iterdir(), reverse=True) if p.is_dir() and (p / 'vista.json').exists()]
                    body = json.dumps(data).encode()
                    mime = 'application/json'
                elif url.path == '/api/catalog':
                    data = []
                    for folder in sorted(RESULTS.iterdir(), reverse=True):
                        if not folder.is_dir() or not (folder / 'vista.json').exists():
                            continue
                        try:
                            cfg = json.loads((folder / 'config.json').read_text(encoding='utf-8'))
                            data.append({'run': folder.name, 'scenario_name': cfg.get('scenario_name', 'Anterior'),
                                         'run_label': cfg.get('run_label', ''), 'algorithm': cfg.get('algorithm', ''),
                                         'capacity': cfg.get('capacity', '')})
                        except (OSError, ValueError):
                            data.append({'run': folder.name})
                    body = json.dumps(data).encode()
                    mime = 'application/json'
                elif url.path in ('/api/view', '/api/export', '/api/graphs', '/api/day', '/api/installation-day','/api/diagnostico','/api/execution','/api/budget-day'):
                    run = parse_qs(url.query).get('run', [''])[0]
                    if not run:
                        pointer=RESULTS/'ultimo.json'
                        run = json.loads(pointer.read_text(encoding='utf-8'))['folder']
                    folder = (RESULTS / run).resolve()
                    if folder.parent != RESULTS.resolve() or not folder.is_dir():
                        self.send_error(400)
                        return
                    if url.path == '/api/budget-day':
                        from presupuesto_panel import budget_day
                        day=parse_qs(url.query).get('date',[''])[0]
                        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',day):
                            self.send_error(400); return
                        body=json.dumps(budget_day(folder,day),allow_nan=False).encode()
                        self.send_response(200)
                        self.send_header('Content-Type','application/json')
                        self.send_header('Content-Length',str(len(body)))
                        self.end_headers(); self.wfile.write(body); return
                    if url.path == '/api/execution':
                        after = max(0, int(parse_qs(url.query).get('after', ['0'])[0]))
                        body = json.dumps(execution_rows(folder, after), allow_nan=False).encode()
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/json')
                        self.send_header('Cache-Control', 'no-store')
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers(); self.wfile.write(body); return
                    if url.path == '/api/diagnostico':
                        body=json.dumps(diagnostics(folder),ensure_ascii=False,allow_nan=False).encode('utf-8')
                        self.send_response(200)
                        self.send_header('Content-Type','application/json; charset=utf-8')
                        self.send_header('Cache-Control','no-store')
                        self.send_header('Content-Length',str(len(body)))
                        self.end_headers();self.wfile.write(body);return
                    if url.path in ('/api/day','/api/installation-day'):
                        day = parse_qs(url.query).get('date', [''])[0]
                        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
                            self.send_error(400)
                            return
                        rows = []
                        prefix = 'instalacion_' if url.path == '/api/installation-day' else 'mediciones_'
                        with (folder / (prefix + day + '.ndjson')).open(encoding='utf-8') as stream:
                            for line in stream:
                                try:
                                    rows.append(json.loads(line))
                                except ValueError:
                                    # Una escritura en curso no invalida las filas completas anteriores.
                                    break
                        body = json.dumps(rows, allow_nan=False).encode()
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/json')
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    name = {'/api/view':'vista.json','/api/export':'ciclos.json','/api/graphs':'graficos.html'}[url.path]
                    if url.path == '/api/export':
                        # Descargar archivos grandes por bloques, no leerlos enteros en RAM.
                        with (folder / name).open('rb') as stream:
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/json; charset=utf-8')
                            self.send_header('Content-Disposition', 'attachment; filename="ciclos.json"')
                            self.send_header('Content-Length', str((folder / name).stat().st_size))
                            self.end_headers()
                            shutil.copyfileobj(stream, self.wfile, length=1024 * 1024)
                        return
                    if url.path == '/api/view':
                        view = json.loads((folder/name).read_text(encoding='utf-8'))
                        view['occupancy'] = load_occupancy(folder)
                        body = json.dumps(view,ensure_ascii=False,allow_nan=False).encode('utf-8')
                    else:
                        body = (folder / name).read_bytes()
                    mime = 'text/html; charset=utf-8' if url.path=='/api/graphs' else 'application/json; charset=utf-8'
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header('Content-Type', mime)
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (OSError, ValueError, KeyError):
                self.send_error(503, 'No hay resultados disponibles')
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print(f'Panel: http://127.0.0.1:{args.port} | Solo lectura | Ctrl+C para cerrar', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
