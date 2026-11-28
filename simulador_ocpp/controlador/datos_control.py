"""Contratos de entrada y escritura atomica de resultados del controlador v2."""
import csv
import hashlib
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / 'datos'


def epoch(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('Cada timestamp debe incluir zona horaria')
    return dt.timestamp()


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def rows(path):
    previous = None
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream, delimiter=';')
        required = {'timestamp_utc', 'p_installation_kw', 'quality'}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(f'CSV sin columnas requeridas: {path}')
        for row in reader:
            t = epoch(row['timestamp_utc'])
            if previous is not None and t <= previous:
                raise ValueError(f'Tiempo duplicado o desordenado: {path}')
            previous = t
            try:
                p = float(row['p_installation_kw'])
            except (ValueError, TypeError):
                p = None
            if p is not None and (not math.isfinite(p) or p < 0):
                p = None
            yield {'t': t, 'p': p, 'quality': row['quality']}


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
    # En Windows un lector breve del panel puede bloquear el reemplazo atomico.
    for attempt in range(25):
        try:
            temporary.replace(path)
            break
        except PermissionError:
            if attempt == 24:
                raise
            time.sleep(.02)


def append_json(path, data):
    with Path(path).open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + '\n')
