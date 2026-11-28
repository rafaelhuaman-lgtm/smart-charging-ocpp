"""Lectura incremental de ciclos para graficos de ejecucion; nunca modifica el ensayo."""
import json
import threading
from registro_instalacion import installation_point

_lock = threading.Lock()
_cache = {}


def execution_rows(folder, after=0):
    path = folder / 'ciclos.ndjson'
    with _lock:
        key = str(path)
        if key not in _cache:
            if len(_cache) >= 4:
                _cache.pop(next(iter(_cache)))
            _cache[key] = dict(offset=0, rows=[])
        item = _cache[key]
        if path.stat().st_size < item['offset']:
            item.update(offset=0, rows=[])
        with path.open('rb') as stream:
            stream.seek(item['offset'])
            while True:
                position = stream.tell()
                line = stream.readline()
                if not line or not line.endswith(b'\n'):
                    break
                try:
                    cycle = json.loads(line)
                except ValueError:
                    break
                point = installation_point(cycle)
                point['wall_utc'] = cycle.get('wall_utc')
                point['execution_index'] = len(item['rows']) + 1
                item['rows'].append(point)
                item['offset'] = stream.tell()
        # El indice de lectura no supone que los numeros de ciclo sean contiguos.
        return dict(rows=item['rows'][after:], cursor=len(item['rows']))
