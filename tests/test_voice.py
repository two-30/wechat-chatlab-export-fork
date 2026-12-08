"""仅使用人工构造的数据库及现场合成音频，不读取微信或真实聊天。"""
import array
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import export_voice_files as voice

SILK = b'\x02#!SILK_V3synthetic-placeholder'
SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.dbroot = self.root / 'decrypted'
        self.output = self.root / 'voices'
        (self.dbroot / 'contact').mkdir(parents=True)
        (self.dbroot / 'message').mkdir()
        with sqlite3.connect(self.dbroot / 'contact/contact.db') as db:
            db.execute('CREATE TABLE contact(username TEXT, nick_name TEXT, remark TEXT)')
            db.executemany('INSERT INTO contact VALUES (?,?,?)', [
                ('demo_alice', '示例甲</script><script>danger()</script>', ''),
                ('demo_group@chatroom', '示例群', ''), ('demo_other', '示例其他', '')])

    def tearDown(self):
        self.temp.cleanup()

    def messages(self, ids, chat='demo_alice'):
        table = 'Msg_' + hashlib.md5(chat.encode()).hexdigest()
        with sqlite3.connect(self.dbroot / 'message/message_0.db') as db:
            db.execute('CREATE TABLE Name2Id(user_name TEXT)')
            db.execute("INSERT INTO Name2Id VALUES ('demo_alice')")
            db.execute(f'CREATE TABLE "{table}"(local_id INTEGER,local_type INTEGER,real_sender_id INTEGER,'
                       'create_time INTEGER,message_content TEXT,server_id INTEGER)')
            db.executemany(f'INSERT INTO "{table}" VALUES (?,34,1,1704067199,?,?)',
                           [(i, '<msg><voicemsg voicelength="1000"/></msg>', server) for i, server in enumerate(ids, 1)])

    def media(self, shard, names, records):
        with sqlite3.connect(self.dbroot / f'message/media_{shard}.db') as db:
            db.execute('CREATE TABLE Name2Id(user_name TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO Name2Id VALUES (?)', [(name,) for name in names])
            db.execute('CREATE TABLE VoiceInfo(chat_name_id INTEGER,create_time INTEGER,local_id INTEGER,'
                       'svr_id INTEGER,voice_data BLOB,data_index TEXT DEFAULT "0")')
            db.executemany('INSERT INTO VoiceInfo(chat_name_id,svr_id,voice_data) VALUES (?,?,?)', records)

    def test_multiple_media_shards_group_mapping_and_raw_bytes(self):
        self.messages([101, 102], 'demo_group@chatroom')
        self.media(0, ['demo_other', 'demo_group@chatroom'], [(1, 101, b'wrong-chat'), (2, 101, SILK)])
        self.media(1, ['demo_group@chatroom'], [(1, 102, SILK + b'two')])
        report = voice.export_voices(self.dbroot, '示例群', self.output)
        self.assertTrue(report['complete'])
        self.assertEqual(report['exported'], 2)
        for row, raw in zip(report['voices'], [SILK, SILK + b'two']):
            self.assertEqual((self.output / row['silk']).read_bytes(), raw)
            self.assertEqual(row['silkSha256'], hashlib.sha256(raw).hexdigest())
            self.assertTrue(row['silk'].startswith('silk/2024-01/'))
            self.assertNotIn('mp3', row)
        html = (self.output / 'index.html').read_text()
        self.assertNotIn('</script><script>danger()', html)
        self.assertIn('\\u003c/script>', html)
        with self.assertRaises(FileExistsError):
            voice.export_voices(self.dbroot, '示例群', self.output)

    def test_missing_empty_and_no_server_id_are_explicit(self):
        self.messages([101, 102, 103, 0])
        self.media(0, ['demo_alice'], [(1, 101, SILK), (1, 103, b'')])
        report = voice.export_voices(self.dbroot, 'demo_alice', self.output)
        self.assertEqual([row['status'] for row in report['voices']],
                         ['exported', 'missing_media', 'empty_media', 'no_server_id'])
        self.assertEqual((report['exported'], report['missing'], report['complete']), (1, 3, False))

    def test_duplicate_media_id_stops_before_output(self):
        self.messages([101])
        for shard in (0, 1):
            self.media(shard, ['demo_alice'], [(1, 101, SILK)])
        with self.assertRaisesRegex(voice.ExportError, '重复'):
            voice.export_voices(self.dbroot, 'demo_alice', self.output)
        self.assertFalse(self.output.exists())

    def test_missing_media_database_and_unsupported_format(self):
        self.messages([101])
        with self.assertRaisesRegex(voice.ExportError, 'include-media'):
            voice.export_voices(self.dbroot, 'demo_alice', self.output)
        self.media(0, ['demo_alice'], [(1, 101, b'unsupported')])
        with self.assertRaisesRegex(voice.ExportError, 'SILK'):
            voice.export_voices(self.dbroot, 'demo_alice', self.output)
        self.assertFalse(self.output.exists())

    def test_cli_reports_partial_export_and_private_permissions(self):
        self.messages([101, 102])
        self.media(0, ['demo_alice'], [(1, 101, SILK)])
        run = subprocess.run([sys.executable, str(SCRIPTS / 'export_voice_files.py'), '--db-dir', str(self.dbroot),
                              '--chat', 'demo_alice', '--output-dir', str(self.output)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.output / 'index.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual(next(self.output.rglob('*.silk')).stat().st_mode & 0o777, 0o600)

    def test_output_inside_repository_is_rejected(self):
        with self.assertRaisesRegex(voice.ExportError, '仓库之外'):
            voice.export_voices(self.dbroot, 'demo_alice', SCRIPTS.parent / 'exports')

    @unittest.skipUnless(importlib.util.find_spec('pysilk') and shutil.which('ffmpeg'), '可选语音依赖未安装')
    def test_generated_silk_to_mp3_end_to_end(self):
        import pysilk
        samples = array.array('h', (int(6000 * math.sin(2 * math.pi * 440 * i / 24000)) for i in range(24000)))
        if sys.byteorder != 'little':
            samples.byteswap()
        encoded = io.BytesIO()
        pysilk.encode(io.BytesIO(samples.tobytes()), encoded, 24000, 24000, tencent=True)
        blob = encoded.getvalue()
        self.messages([101])
        self.media(0, ['demo_alice'], [(1, 101, blob)])
        report = voice.export_voices(self.dbroot, 'demo_alice', self.output, mp3=True)
        row = report['voices'][0]
        self.assertTrue(row['mp3DecodeVerified'])
        self.assertGreater(row['decodedMilliseconds'], 900)
        self.assertLess(row['decodedMilliseconds'], 1100)
        self.assertEqual((self.output / row['silk']).read_bytes(), blob)
        self.assertEqual(row['mp3Sha256'], hashlib.sha256((self.output / row['mp3']).read_bytes()).hexdigest())
        self.assertEqual(row['recordedMilliseconds'], 1000)

    @unittest.skipUnless(importlib.util.find_spec('pysilk') and shutil.which('ffmpeg'), '可选语音依赖未安装')
    def test_conversion_failure_does_not_write_completion_index(self):
        import pysilk
        self.messages([101])
        self.media(0, ['demo_alice'], [(1, 101, SILK)])
        with mock.patch.object(pysilk, 'decode', side_effect=pysilk.SilkError('synthetic')):
            with self.assertRaisesRegex(voice.ExportError, '解码失败'):
                voice.export_voices(self.dbroot, 'demo_alice', self.output, mp3=True)
        self.assertTrue(list(self.output.rglob('*.silk')))
        self.assertFalse((self.output / 'index.json').exists())


if __name__ == '__main__':
    unittest.main()
