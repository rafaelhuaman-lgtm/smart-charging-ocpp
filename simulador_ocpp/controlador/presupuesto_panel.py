"""Presupuesto registrado: lectura incremental, sin reconstruirlo desde la reserva."""
import json
import threading
from collections import OrderedDict

_cache = OrderedDict()
_lock = threading.Lock()

def budget_day(folder, day):
    path = folder / 'ciclos.ndjson'
    if not path.exists():
        return []
    with _lock:
        key = str(path.resolve())
        item = _cache.setdefault(key, dict(offset=0, days={}))
        _cache.move_to_end(key)
        while len(_cache) > 4:
            _cache.popitem(last=False)
        if path.stat().st_size < item['offset']:
            item.update(offset=0, days={})
        with path.open('rb') as stream:
            stream.seek(item['offset'])
            while True:
                line = stream.readline()
                if not line or not line.endswith(b'\n'):
                    break
                try:
                    state = json.loads(line)
                except ValueError:
                    break
                stamp = state.get('source_timestamp_utc')
                if stamp:
                    item['days'].setdefault(stamp[:10], []).append(dict(
                        source_timestamp_utc=stamp, cycle=state.get('cycle'),
                        budget_kw=state.get('budget_kw')))
                item['offset'] = stream.tell()
        return item['days'].get(day, [])
