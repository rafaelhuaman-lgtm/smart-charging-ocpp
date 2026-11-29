"""Restaurar entradas versionadas sin sobrescribir datos locales diferentes."""
import argparse
import gzip
import hashlib
import json
import shutil
import tempfile
from pathlib import Path, PurePosixPath

from datos_control import INPUTS, digest

PACKAGE = INPUTS / 'distribucion'


def inside(root, relative):
    rel = PurePosixPath(relative)
    if not relative or rel.is_absolute() or '..' in rel.parts or '\\' in relative or ':' in relative:
        raise ValueError('Ruta no permitida en el paquete: ' + relative)
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or path == root.resolve():
        raise ValueError('Ruta fuera del destino: ' + relative)
    return path


def restore(package=PACKAGE, destination=INPUTS, verify_only=False):
    package, destination = Path(package), Path(destination)
    manifest = json.loads((package / 'manifest.json').read_text(encoding='utf-8'))
    if manifest.get('version') != 1 or not manifest.get('files'):
        raise ValueError('Paquete de datos incompatible o vacio')
    entries = manifest['files']
    seen = set()
    for item in entries:
        inside(package, item['stored'])
        target = inside(destination, item['target'])
        if target in seen or item['compression'] not in ('none', 'gzip'):
            raise ValueError('Destino duplicado o compresion desconocida')
        seen.add(target)
        # Check conflicts before writing anything, including a user's active source.
        if target.exists() and digest(target) != item['sha256']:
            raise ValueError('Se conserva el archivo local diferente: ' + str(target)
                             + '. Utiliza --destino con una carpeta nueva.')
        if verify_only and not target.is_file():
            raise ValueError('Falta restaurar: ' + str(target))
    if verify_only:
        return len(entries)
    destination.mkdir(parents=True, exist_ok=True)
    # Stage and validate every payload before publishing any file. No extractall.
    with tempfile.TemporaryDirectory(prefix='.restaurar_', dir=destination) as tmp:
        stage = Path(tmp)
        for item in entries:
            source = inside(package, item['stored'])
            if digest(source) != item['stored_sha256']:
                raise ValueError('Paquete alterado: ' + item['stored'])
            target = inside(stage, item['target'])
            target.parent.mkdir(parents=True, exist_ok=True)
            opener = gzip.open if item['compression'] == 'gzip' else open
            checksum, size = hashlib.sha256(), 0
            with opener(source, 'rb') as inp, target.open('wb') as out:
                while chunk := inp.read(1024 * 1024):
                    size += len(chunk)
                    if size > item['bytes']:
                        raise ValueError('Tamano descomprimido inesperado')
                    checksum.update(chunk)
                    out.write(chunk)
            if size != item['bytes'] or checksum.hexdigest() != item['sha256']:
                raise ValueError('Datos restaurados distintos del manifiesto: ' + item['target'])
        # Activate the portable source only after all data files have been installed.
        for item in sorted(entries, key=lambda x: x['target'] == 'fuente_activa.json'):
            target = inside(destination, item['target'])
            if target.exists():
                if digest(target) != item['sha256']:
                    raise ValueError('El destino cambio durante la restauracion: ' + str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(inside(stage, item['target'])), str(target))
    return len(entries)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destino', type=Path, default=INPUTS)
    parser.add_argument('--verificar', action='store_true', help='Comprobar datos ya restaurados sin escribir')
    args = parser.parse_args()
    count = restore(destination=args.destino, verify_only=args.verificar)
    print(f'{count} archivos verificados en {args.destino.resolve()}')


if __name__ == '__main__':
    main()
