import gzip
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import importar_referencia
from restaurar_datos import restore


def checksum(data):
    return hashlib.sha256(data).hexdigest()


class PortableInputsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.package = self.root / 'package'
        self.package.mkdir()
        self.destination = self.root / 'other_computer' / 'datos'
        self.payload = b'timestamp_utc;p_installation_kw;quality\r\n2021-01-01T00:00:00+00:00;1;observada\r\n'
        self.entries = []
        self.add('actual/referencia.csv', self.payload, compressed=True)
        pointer = {'mode': 'snapshot', 'version': 1, 'folder': 'actual',
                   'files': {'referencia.csv': checksum(self.payload)}}
        self.add('fuente_activa.json', json.dumps(pointer).encode())
        self.save()

    def add(self, target, payload, compressed=False):
        stored = target + ('.gz' if compressed else '')
        data = gzip.compress(payload, mtime=0) if compressed else payload
        path = self.package / stored
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.entries.append(dict(target=target, stored=stored,
            compression='gzip' if compressed else 'none', bytes=len(payload),
            sha256=checksum(payload), stored_sha256=checksum(data)))

    def save(self):
        (self.package / 'manifest.json').write_text(json.dumps({'version': 1, 'files': self.entries}))

    def test_restore_exact_bytes_then_idempotent_and_portable_refresh(self):
        self.assertEqual(restore(self.package, self.destination), 2)
        path = self.destination / 'actual/referencia.csv'
        self.assertEqual(path.read_bytes(), self.payload)
        before = path.stat().st_mtime_ns
        self.assertEqual(restore(self.package, self.destination), 2)
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertEqual(restore(self.package, self.destination, True), 2)
        with patch.object(importar_referencia, 'INPUTS', self.destination), \
             patch.object(importar_referencia, 'prepare', side_effect=AssertionError('No external source allowed')):
            self.assertEqual(importar_referencia.refresh_active(), path.parent)
            path.write_bytes(b'altered')
            with self.assertRaisesRegex(ValueError, 'alterada'):
                importar_referencia.refresh_active()

    def test_conflict_preserves_local_data_and_writes_nothing_else(self):
        self.destination.mkdir(parents=True)
        existing = self.destination / 'fuente_activa.json'
        existing.write_bytes(b'local configuration')
        with self.assertRaisesRegex(ValueError, 'conserva'):
            restore(self.package, self.destination)
        self.assertEqual(existing.read_bytes(), b'local configuration')
        self.assertFalse((self.destination / 'actual').exists())

    def test_corruption_does_not_publish_partially_valid_package(self):
        (self.package / 'fuente_activa.json').write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'alterado'):
            restore(self.package, self.destination)
        self.assertFalse((self.destination / 'actual').exists())
        self.assertFalse((self.destination / 'fuente_activa.json').exists())

    def test_wrong_uncompressed_hash_rejected(self):
        self.entries[0]['sha256'] = '0' * 64
        self.save()
        with self.assertRaisesRegex(ValueError, 'distintos'):
            restore(self.package, self.destination)
        self.assertFalse((self.destination / 'actual').exists())

    def test_path_escape_and_duplicate_target_rejected(self):
        for target in ('../outside', '/outside', 'C:/outside', 'actual\\outside', 'fuente_activa.json'):
            with self.subTest(target=target):
                self.entries[0]['target'] = target
                self.save()
                with self.assertRaises(ValueError):
                    restore(self.package, self.destination)
        self.assertFalse((self.root / 'outside').exists())

    def test_verify_missing_never_creates_files(self):
        with self.assertRaisesRegex(ValueError, 'Falta restaurar'):
            restore(self.package, self.destination, True)
        self.assertFalse(self.destination.exists())


if __name__ == '__main__':
    unittest.main()
