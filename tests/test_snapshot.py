"""Synthetic filesystem tests; never attach a debugger or use a live account."""
import json
import importlib.util
import os
from pathlib import Path
import sqlite3
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import decrypt_snapshot as recovery


class SnapshotTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('sqlcipher'), 'optional SQLCipher CLI is not installed')
    def test_real_sqlcipher_wal_recovery_and_key_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, work = root / 'synthetic-db', root / 'private'
            (source / 'contact').mkdir(parents=True)
            (source / 'message').mkdir()
            work.mkdir()
            paths = ['contact/contact.db', 'message/message_0.db', 'message/media_0.db']
            key = os.urandom(32).hex()
            keys = {name: {'enc_key': key} for name in paths}
            (work / 'config.json').write_text(json.dumps({'db_dir': str(source), 'keys_file': 'keys.json'}))
            (work / 'keys.json').write_text(json.dumps(keys))
            writers = []
            try:
                for name in paths:
                    writer = subprocess.Popen([shutil.which('sqlcipher'), str(source / name)],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, text=True)
                    writers.append(writer)
                    salt = os.urandom(16).hex()
                    writer.stdin.write('.bail on\nPRAGMA key = "x\'' + key + salt + '\'";\n'
                                       'PRAGMA cipher_compatibility = 4;\n'
                                       'CREATE TABLE demo(value TEXT);\n'
                                       "INSERT INTO demo VALUES ('main-db-value');\n"
                                       'PRAGMA journal_mode=WAL;\nPRAGMA wal_autocheckpoint=0;\n'
                                       "INSERT INTO demo VALUES ('wal-only-value');\n.print READY\n")
                    writer.stdin.flush()
                    while True:
                        line = writer.stdout.readline()
                        if line.strip() == 'READY':
                            break
                        if not line:
                            self.fail('Synthetic SQLCipher writer failed before ready')
                    self.assertGreater(Path(str(source / name) + '-wal').stat().st_size, 0)
                # Verify the capture helper's HMAC check without importing a real debugger.
                spec = importlib.util.spec_from_file_location('synthetic_capture',
                        Path(__file__).resolve().parents[1] / 'scripts/capture_verified_keys.py')
                helper = importlib.util.module_from_spec(spec)
                with mock.patch.dict(sys.modules, {'lldb': mock.Mock()}):
                    spec.loader.exec_module(helper)
                with (source / paths[0]).open('rb') as stream:
                    page = stream.read(4096)
                self.assertTrue(helper.key_matches_page(bytes.fromhex(key), page))
                self.assertFalse(helper.key_matches_page(bytes(32), page))
                (work / 'all_keys_compat.json').write_text(json.dumps({name: keys[name] for name in paths[:2]}))
                debugger, result = mock.Mock(), mock.Mock()
                debugger.GetSelectedTarget().GetTriple.return_value = 'arm64-apple-macosx'
                debugger.GetSelectedTarget().BreakpointCreateByName.return_value.GetNumLocations.return_value = 1
                debugger.GetSelectedTarget().BreakpointCreateByName.return_value.GetID.return_value = 1
                helper.arm(debugger, json.dumps(str(work)), result, {})
                self.assertTrue(json.loads((work / 'verified-key-status.json').read_text())['ready'])
                helper.arm(debugger, '--include-media ' + json.dumps(str(work)), result, {})
                state = json.loads((work / 'verified-key-status.json').read_text())
                self.assertEqual((state['requiredCount'], state['requiredMatched'], state['ready']), (3, 2, False))
                with mock.patch.object(recovery, 'ensure_quit'):
                    recovery.snapshot(work, include_media=True)
            finally:
                for writer in writers:
                    writer.communicate('.quit\n', timeout=15)
            previous_umask = os.umask(0o077)
            try:
                recovery.decrypt(work, shutil.which('sqlcipher'), work / 'decrypted')
            finally:
                os.umask(previous_umask)
            for name in paths:
                with sqlite3.connect(work / 'decrypted' / name) as db:
                    self.assertEqual(db.execute('SELECT value FROM demo').fetchall(),
                                     [('main-db-value',), ('wal-only-value',)])
            self.assertEqual((work / 'decrypted' / paths[0]).stat().st_mode & 0o777, 0o600)
            with self.assertRaises(RuntimeError):
                recovery.decrypt(work, shutil.which('sqlcipher'), work / 'decrypted')

    def test_snapshot_keeps_wal_and_never_changes_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, work = root / 'synthetic-db', root / 'private'
            (source / 'contact').mkdir(parents=True)
            (source / 'message').mkdir()
            work.mkdir()
            paths = ['contact/contact.db', 'message/message_0.db']
            for name in paths:
                with sqlite3.connect(source / name) as db:
                    db.execute('CREATE TABLE demo(value TEXT)')
                Path(str(source / name) + '-wal').write_bytes(b'synthetic-wal-placeholder')
            (work / 'config.json').write_text(json.dumps({'db_dir': str(source), 'keys_file': 'keys.json'}))
            (work / 'keys.json').write_text(json.dumps({name: {'enc_key': 'synthetic-not-real'} for name in paths}))
            original = {path: recovery.sha256(path) for path in source.rglob('*') if path.is_file()}
            with mock.patch.object(recovery, 'ensure_quit'):
                recovery.snapshot(work)
            state = json.loads((work / 'snapshot-status.json').read_text())
            copied = Path(state['directory'])
            manifest = json.loads((copied / 'manifest.json').read_text())
            self.assertEqual(len(manifest['databases']), 2)
            for entry in manifest['databases']:
                self.assertEqual([f['suffix'] for f in entry['files']], ['', '-wal'])
                for item in entry['files']:
                    path = Path(str(copied / entry['path']) + item['suffix'])
                    self.assertEqual(recovery.sha256(path), item['sha256'])
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(original, {path: recovery.sha256(path) for path in original})

    def test_source_changes_abort_before_recording_valid_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, work = root / 'dbs', root / 'private'
            (source / 'contact').mkdir(parents=True)
            (source / 'message').mkdir()
            work.mkdir()
            names = ['contact/contact.db', 'message/message_0.db']
            for name in names:
                (source / name).write_bytes(b'synthetic')
            (work / 'config.json').write_text(json.dumps({'db_dir': str(source), 'keys_file': 'keys.json'}))
            (work / 'keys.json').write_text(json.dumps({name: {} for name in names}))
            original_copy = recovery.shutil.copyfile

            def mutate(origin, target):
                result = original_copy(origin, target)
                with origin.open('ab') as stream:
                    stream.write(b'changed')
                return result

            with mock.patch.object(recovery, 'ensure_quit'), mock.patch.object(recovery.shutil, 'copyfile', side_effect=mutate):
                with self.assertRaises(RuntimeError):
                    recovery.snapshot(work)
            self.assertFalse((work / 'snapshot-status.json').exists())

    def test_traversal_rejected(self):
        for value in ('../bad.db', '/tmp/bad.db', ''):
            with self.assertRaises(RuntimeError):
                recovery.safe_relative(value)

    def test_media_snapshot_is_opt_in_and_requires_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, work = root / 'dbs', root / 'private'
            (source / 'contact').mkdir(parents=True)
            (source / 'message').mkdir()
            work.mkdir()
            names = ['contact/contact.db', 'message/message_0.db']
            for name in names:
                (source / name).write_bytes(b'synthetic')
            self.assertEqual(recovery.selected_paths(source), [source / name for name in names])
            with self.assertRaisesRegex(RuntimeError, 'media_'):
                recovery.selected_paths(source, include_media=True)
            media = source / 'message/media_0.db'
            media.write_bytes(b'synthetic-media')
            Path(str(media) + '-wal').write_bytes(b'synthetic-media-wal')
            self.assertNotIn(media, recovery.selected_paths(source))
            (work / 'config.json').write_text(json.dumps({'db_dir': str(source), 'keys_file': 'keys.json'}))
            (work / 'keys.json').write_text(json.dumps({name: {} for name in names}))
            with mock.patch.object(recovery, 'ensure_quit'):
                with self.assertRaisesRegex(RuntimeError, '密钥不齐'):
                    recovery.snapshot(work, include_media=True)
                self.assertFalse((work / 'snapshot-status.json').exists())
                (work / 'keys.json').write_text(json.dumps({name: {} for name in names + ['message/media_0.db']}))
                recovery.snapshot(work, include_media=True)
            state = json.loads((work / 'snapshot-status.json').read_text())
            copied = Path(state['directory'])
            self.assertEqual((copied / 'message/media_0.db-wal').read_bytes(), b'synthetic-media-wal')


if __name__ == '__main__':
    unittest.main()
