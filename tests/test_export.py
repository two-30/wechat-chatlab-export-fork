"""All records here are invented. No account, key, or database is read from WeChat."""
import contextlib
import datetime
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_call_report as report
import wechat_to_chatlab as bridge


def stamp(value):
    return int(datetime.datetime.fromisoformat(value).timestamp())


def bubble(text, invite="demo-call-one"):
    return ('<voipmsg><VoIPBubbleMsg><msg>' + text + '</msg><roomid>demo-room</roomid>'
            '<inviteid64>' + invite + '</inviteid64><roomkey>synthetic-room-key</roomkey>'
            '</VoIPBubbleMsg></voipmsg>')


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / 'contact').mkdir()
        (self.root / 'message').mkdir()
        with sqlite3.connect(self.root / 'contact/contact.db') as db:
            db.execute('CREATE TABLE contact (username TEXT, nick_name TEXT, remark TEXT)')
            db.executemany('INSERT INTO contact VALUES (?, ?, ?)', [
                ('demo_alice', '示例甲', ''), ('demo_bob', '示例乙', ''),
                ('demo_group@chatroom', '示例群聊', '')])
        self.contacts = bridge.contacts_at(self.root)

    def tearDown(self):
        self.temporary.cleanup()

    def database(self, index, chat, names, rows):
        table = 'Msg_' + hashlib.md5(chat.encode()).hexdigest()
        with sqlite3.connect(self.root / f'message/message_{index}.db') as db:
            db.execute('CREATE TABLE Name2Id (user_name TEXT)')
            db.executemany('INSERT INTO Name2Id VALUES (?)', [(name,) for name in names])
            db.execute(f'CREATE TABLE "{table}" (local_id INTEGER, local_type INTEGER, '
                       'real_sender_id INTEGER, create_time INTEGER, message_content BLOB, server_id INTEGER)')
            db.executemany(f'INSERT INTO "{table}" VALUES (?, ?, ?, ?, ?, ?)', rows)

    def test_group_sender_voice_and_per_database_mapping(self):
        import zstandard
        voice = ('demo_bob:\n<msg><voicemsg voicelength="1260" length="50000" '
                 'aeskey="synthetic-media-key" voiceurl="https://example.invalid/audio"/></msg>')
        moment = stamp('2024-01-15T10:00:00+08:00')
        self.database(0, 'demo_group@chatroom', ['demo_alice', 'demo_bob', ''], [
            (1, 1, 1, moment, zstandard.ZstdCompressor().compress('demo_alice:\n合成文本'.encode()), 1001),
            (2, 34, 3, moment, voice, 1002)])
        self.database(1, 'demo_group@chatroom', ['demo_bob'], [(1, 1, 1, moment, '另一条合成消息', 0)])
        doc = bridge.export_chat(self.root, 'demo_group@chatroom', self.contacts)
        self.assertEqual([m['sender'] for m in doc['messages']], ['demo_alice', 'demo_bob', 'demo_bob'])
        self.assertEqual(doc['messages'][0]['content'], '合成文本')
        detail = json.loads(doc['messages'][1]['content'].split('voiceDetails=')[1])
        self.assertEqual(detail['durationMilliseconds'], 1260)
        self.assertEqual(detail['durationSeconds'], 1.26)
        self.assertNotIn('synthetic-media-key', json.dumps(doc))
        self.assertNotIn('example.invalid/audio', json.dumps(doc))
        self.assertEqual(len({m['platformMessageId'] for m in doc['messages']}), 3)
        self.assertIn('message_1.db', doc['messages'][2]['platformMessageId'])

    def test_private_chat_call_and_duplicate_server_id(self):
        self.database(0, 'demo_alice', ['demo_alice'], [
            (1, 50, 1, 1700000000, bubble('通话时长 01:05'), 1001)])
        doc = bridge.export_chat(self.root, 'demo_alice', self.contacts)
        detail = json.loads(doc['messages'][0]['content'].split('callDetails=')[1])
        self.assertEqual(detail['durationSeconds'], 65)
        self.assertTrue(detail['connected'])
        self.assertNotIn('synthetic-room-key', json.dumps(doc))
        self.database(1, 'demo_alice', ['demo_alice'], [
            (2, 1, 1, 1700000001, '合成重复 ID 消息', 1001)])
        with self.assertRaises(bridge.ExportError):
            bridge.export_chat(self.root, 'demo_alice', self.contacts)

    def test_unresolved_sender_stops_export(self):
        self.database(0, 'demo_alice', [''], [(1, 1, 1, 1700000000, '合成消息', 0)])
        with self.assertRaises(bridge.ExportError):
            bridge.export_chat(self.root, 'demo_alice', self.contacts)

    def test_quoted_reply_uses_only_new_text(self):
        xml = '<msg><appmsg><type>57</type><title>新的回复</title><refermsg><content>旧消息</content></refermsg></appmsg></msg>'
        self.assertEqual(bridge.app_message((57 << 32) | 49, xml), (25, '新的回复'))


class MetadataTests(unittest.TestCase):
    def test_voice_unknown_and_zero_are_different(self):
        for xml in ('', '<msg/>', '<voicemsg voicelength="-1"/>',
                    '<voicemsg voicelength="oops"/>', '<voicemsg length="5000"/>'):
            result = bridge.voice_details(xml)
            self.assertFalse(result['durationKnown'])
            self.assertIsNone(result['durationSeconds'])
        result = bridge.voice_details('<voicemsg voicelength="0"/>')
        self.assertTrue(result['durationKnown'])
        self.assertEqual(result['durationMilliseconds'], 0)

    def test_call_outcomes_and_adjacent_roots(self):
        expected = [('通话时长 01:02:03', True, 3723), ('通话中断 09:18', True, 558),
                    ('已取消', False, None), ('未应答', False, None),
                    ('已在其它设备接听', True, None), ('未知新状态', None, None)]
        for text, connected, seconds in expected:
            with self.subTest(text=text):
                result = bridge.call_details(bubble(text) + '<extra/>', 'synthetic-message')
                self.assertIs(result['connected'], connected)
                self.assertEqual(result['durationSeconds'], seconds)
                self.assertEqual(result['durationKnown'], seconds is not None)
        invite = bridge.call_details('<voipinvitemsg><status>1</status></voipinvitemsg>', 'demo')
        self.assertEqual(invite['status'], 'invitation_only')
        self.assertIsNone(invite['connected'])


class MonthlyReportTests(unittest.TestCase):
    def test_group_across_month_boundary_and_fill_missing_month(self):
        def message(date, text, identifier):
            return {'timestamp': stamp(date), 'type': 23,
                    'content': bridge.call_message(bubble(text, identifier), date)}
        messages = [
            message('2024-01-31T23:59:58+08:00', '已在其它设备接听', 'one'),
            message('2024-02-01T00:00:02+08:00', '通话时长 01:00', 'one'),
            message('2024-02-01T00:00:05+08:00', '通话时长 01:30', 'one'),
            message('2024-04-01T10:00:00+08:00', '已取消', 'two')]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'demo.chatlab.json'
            path.write_text(json.dumps({'messages': list(reversed(messages))}))
            with contextlib.redirect_stdout(io.StringIO()):
                report.main(path)
            result = json.loads((Path(directory) / 'demo.chatlab-calls-monthly.json').read_text())
            self.assertEqual(result['totals']['known_duration_seconds'], 90)
            self.assertEqual(result['totals']['duplicate_duration_records_excluded'], 1)
            self.assertEqual([r['month'] for r in result['monthly']], ['2024-01', '2024-02', '2024-03', '2024-04'])
            self.assertEqual(result['monthly'][0]['known_seconds'], 90)
            self.assertEqual(result['monthly'][2]['imported_messages'], 0)
            with self.assertRaises(FileExistsError):
                report.main(path)

    def test_empty_or_old_export_fails_with_explanation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'demo.json'
            for messages in ([], [{'type': 23, 'timestamp': 1700000000, 'content': None}]):
                path.write_text(json.dumps({'messages': messages}))
                with self.assertRaises(ValueError):
                    report.main(path)


if __name__ == '__main__':
    unittest.main()
