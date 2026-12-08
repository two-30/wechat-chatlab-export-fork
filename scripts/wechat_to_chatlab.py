#!/usr/bin/env python3
"""Read decrypted Mac WeChat 4.x SQLite databases and write ChatLab Format.

This tool never opens the live WeChat databases and does not extract keys.
It reads compatible SQLite snapshots in read-only mode.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


class ExportError(Exception):
    pass


def connect_readonly(path):
    if not path.is_file():
        raise ExportError(f"数据库不存在：{path}")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def contacts_at(root):
    path = root / "contact" / "contact.db"
    with connect_readonly(path) as db:
        rows = db.execute("SELECT username, nick_name, remark FROM contact").fetchall()
    return {
        username: {"nickname": nickname or "", "remark": remark or ""}
        for username, nickname, remark in rows
        if username
    }


def display_name(contacts, username):
    item = contacts.get(username, {})
    return item.get("remark") or item.get("nickname") or username


def choose_chat(value, contacts):
    if value in contacts:
        return value
    matches = [
        username for username, item in contacts.items()
        if value in (item["nickname"], item["remark"])
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ExportError("有重名会话，请从 --list 的输出中复制完整账号 ID。")
    # A known WeChat ID may be absent from the contacts table.
    if value.endswith("@chatroom") or value.startswith("wxid_"):
        return value
    raise ExportError("没有匹配的会话；先运行 --list，再复制准确的名称或账号 ID。")


def decode_content(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raw = bytes(value)
    if raw.startswith(b"\x28\xb5\x2f\xfd"):
        try:
            import zstandard
        except ImportError as exc:
            raise ExportError("检测到 Zstandard 压缩文本，请在当前虚拟环境安装 zstandard。") from exc
        import io
        with zstandard.ZstdDecompressor().stream_reader(io.BytesIO(raw)) as stream:
            raw = stream.read()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExportError("遇到不能识别的消息编码；已停止，避免输出乱码或悄悄漏消息。") from exc


# Media binaries are not read. Call outcomes and displayed durations are retained below.
TYPE_MAP = {1: 0, 3: 1, 34: 2, 43: 3, 62: 3, 47: 5, 48: 8,
            50: 23, 42: 27, 51: 80, 10000: 80, 10002: 81}

# WeChat stores the app-message subtype in the high 32 bits on Mac 4.x.
# Parse its XML too, so supported older records with a plain type 49 work.
APP_TYPE_MAP = {1: 0, 3: 24, 4: 24, 5: 7, 6: 4, 7: 24, 8: 5,
                17: 8, 19: 26, 33: 24, 36: 24, 51: 24, 57: 25,
                62: 22, 63: 24, 76: 24, 2000: 21, 2001: 20}


def app_message(raw_type, content):
    subtype = int(raw_type or 0) >> 32
    app = None
    if content:
        try:
            root = ET.fromstring(content)
            app = root if root.tag == 'appmsg' else root.find('.//appmsg')
        except ET.ParseError:
            # Retain malformed or otherwise unsupported records, never drop them.
            pass
    if app is not None:
        try:
            xml_subtype = int(app.findtext('type') or 0)
        except ValueError:
            xml_subtype = 0
        if subtype and xml_subtype and subtype != xml_subtype:
            raise ExportError('应用消息的数据库子类型与 XML 子类型不一致。')
        subtype = xml_subtype or subtype
    mapped = APP_TYPE_MAP.get(subtype, 99)
    if app is None or mapped == 99:
        return mapped, content
    if mapped == 5:
        return mapped, None
    # A quote's title is the new reply. Do not count the quoted old message twice.
    fields = ('title',) if mapped in (0, 25) else ('title', 'des', 'url')
    parts = []
    for field in fields:
        value = app.findtext(field)
        if value and value not in parts:
            parts.append(value)
    return mapped, '\n'.join(parts) if parts else content


def recover_group_sender(raw_content, message_type, known_senders):
    """Use explicit sender metadata when a group's Name2Id entry is blank."""
    content = decode_content(raw_content)
    if not content:
        return None
    prefix, separator, _ = content.partition(':\n')
    if separator and prefix in known_senders:
        return prefix
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    candidates = []
    direct = root.findtext('./fromusername')
    if direct:
        candidates.append(direct)
    if message_type in (3, 34, 43, 62):
        for tag in ('img', 'voicemsg', 'videomsg'):
            for node in root.findall('./' + tag):
                value = node.get('fromusername')
                if value:
                    candidates.append(value)
    if message_type == 49:
        app = root if root.tag == 'appmsg' else root.find('./appmsg')
        if app is not None and app.findtext('type') == '62':
            value = app.findtext('./patinfo/fromusername')
            if value:
                candidates.append(value)
    # Do not use sender IDs inside quoted replies or forwarded old messages.
    candidates = {value for value in candidates if value in known_senders}
    return next(iter(candidates)) if len(candidates) == 1 else None


CALL_DETAILS_MARKER = 'callDetails='
VOICE_DETAILS_MARKER = 'voiceDetails='


def voice_details(content):
    """WeChat voicemsg.voicelength is a duration in milliseconds, not file bytes."""
    details = {'durationMilliseconds': None, 'durationSeconds': None,
               'durationKnown': False, 'durationSource': 'voicemsg@voicelength',
               'sourceUnit': 'milliseconds'}
    text = re.sub(r'^\s*<\?xml[^>]*\?>', '', content or '').strip()
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return details
    nodes = [root] if root.tag == 'voicemsg' else root.findall('.//voicemsg')
    if len(nodes) != 1:
        return details
    value = nodes[0].get('voicelength')
    if value is not None and re.fullmatch(r'\d+', value):
        milliseconds = int(value)
        details.update(durationMilliseconds=milliseconds,
                       durationSeconds=milliseconds / 1000, durationKnown=True)
    return details


def voice_message(content):
    details = voice_details(content)
    ms = details['durationMilliseconds']
    duration = f'{ms // 1000}.{ms % 1000:03d} 秒' if ms is not None else '未知（原记录未提供，不按零时长计算）'
    # Keep only duration metadata; do not export audio URLs, keys, or private XML.
    return ('微信语音\n语音时长：' + duration + '\n' + VOICE_DETAILS_MARKER +
            json.dumps(details, ensure_ascii=False, separators=(',', ':')))


def call_details(raw_content, platform_message_id):
    """Preserve observed call outcomes; a missing duration never means zero."""
    content = decode_content(raw_content) or ''
    text = re.sub(r'^\s*<\?xml[^>]*\?>', '', content).strip()
    bubble = invitation = None
    try:
        # Some WeChat calls contain two adjacent XML roots.
        root = ET.fromstring('<callroot>' + text + '</callroot>')
        bubble = root.find('./voipmsg/VoIPBubbleMsg')
        invitation = root.find('./voipinvitemsg')
    except ET.ParseError:
        pass
    original = bubble.findtext('msg', default='').strip() if bubble is not None else ''
    fallback_text = content if '<' not in content else '原始通话格式未识别，最终结果未知'
    details = {'status': 'unknown', 'connected': None, 'durationSeconds': None,
               'durationKnown': False, 'originalText': original or fallback_text,
               'callId': '', 'identitySource': 'message'}
    status_names = {
        '已在其它设备接听': ('answered_elsewhere', True),
        '已在其他设备接听': ('answered_elsewhere', True),
        '已在其它设备拒绝': ('rejected_elsewhere', False),
        '已在其他设备拒绝': ('rejected_elsewhere', False),
        '未应答': ('unanswered', False), '对方无应答': ('unanswered', False),
        '对方已拒绝': ('rejected', False), '已拒绝': ('rejected', False),
        '对方已取消': ('cancelled', False), '已取消': ('cancelled', False),
        '对方忙线中': ('busy', False), '忙线未接听': ('busy', False),
    }
    match = re.fullmatch(r'(通话时长|通话中断)\s*(\d+):([0-5]\d)(?::([0-5]\d))?', original)
    if match:
        label, first, second, third = match.groups()
        seconds = int(first) * 60 + int(second) if third is None else int(first) * 3600 + int(second) * 60 + int(third)
        details.update(status='connected' if label == '通话时长' else 'interrupted',
                       connected=True, durationSeconds=seconds, durationKnown=True,
                       durationSource='display_text')
    elif original in status_names:
        details['status'], details['connected'] = status_names[original]
    elif original.startswith(('通话时长', '通话中断')):
        details.update(status='connected_duration_unparsed', connected=True)
    if bubble is not None:
        details['sourceRoomType'] = bubble.findtext('room_type')
        room = bubble.findtext('roomid')
        invite = bubble.findtext('inviteid64')
        room_key = bubble.findtext('roomkey')
        if invite not in (None, '', '0'):
            identity = ('wechat-voip-invite', room, invite)
            details['identitySource'] = 'voip_invite_id'
        elif room not in (None, '', '0') and room_key not in (None, '', '0'):
            identity = ('wechat-voip-room', room, room_key)
            details['identitySource'] = 'voip_room_id_and_key'
        else:
            identity = ('wechat-message', platform_message_id)
    else:
        identity = ('wechat-message', platform_message_id)
        if invitation is not None:
            details.update(status='invitation_only', originalText='通话邀请（未记录最终结果）',
                           sourceStatus=invitation.findtext('status'),
                           sourceInviteType=invitation.findtext('invite_type'))
    # Do not export room keys, invitation keys, or participant metadata.
    details['callId'] = 'wechat-call:' + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]
    return details


def call_message(raw_content, platform_message_id):
    details = call_details(raw_content, platform_message_id)
    states = {True: '已接通', False: '未接通', None: '未知'}
    duration = details['durationSeconds']
    duration_text = f'{duration // 3600:02d}:{duration % 3600 // 60:02d}:{duration % 60:02d}' if duration is not None else '未知（原记录未提供，不按零时长计算）'
    # Human-readable lines render in ChatLab; the JSON suffix supports exact SQL aggregation.
    return ('微信通话\n原始状态：' + (details['originalText'] or '未提供') +
            '\n接通状态：' + states[details['connected']] + '\n通话时长：' + duration_text +
            '\n' + CALL_DETAILS_MARKER + json.dumps(details, ensure_ascii=False, separators=(',', ':')))


def export_chat(root, username, contacts):
    table = "Msg_" + hashlib.md5(username.encode()).hexdigest()
    paths = sorted((root / "message").glob("message_[0-9]*.db"))
    if not paths:
        raise ExportError("没有找到 message/message_*.db，请确认解密已完成且目录正确。")
    messages = []
    members = {}
    found_tables = 0
    server_ids = set()
    for path in paths:
        with connect_readonly(path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                continue
            found_tables += 1
            columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
            required = {"local_id", "local_type", "real_sender_id", "create_time", "message_content"}
            if not required <= columns:
                raise ExportError(f"{path.name} 的消息表结构不同，缺少：{sorted(required - columns)}")
            # Name2Id rowids are local to each database. Resolve them before merging.
            names = dict(db.execute("SELECT rowid, user_name FROM Name2Id"))
            known_senders = {value for value in names.values() if value}
            server_column = '"server_id"' if "server_id" in columns else "NULL"
            rows = db.execute(
                f'SELECT local_id, local_type, real_sender_id, create_time, '
                f'message_content, {server_column} FROM "{table}" ORDER BY create_time, local_id'
            )
            for local_id, raw_type, sender_rowid, timestamp, raw_content, server_id in rows:
                message_type = int(raw_type or 0) & 0xFFFFFFFF
                platform_message_id = str(server_id) if server_id and str(server_id) != '0' else f'wechat-local:{path.name}:{table}:{local_id}'
                sender_id = names.get(sender_rowid)
                if not sender_id and message_type in (51, 10000, 10002):
                    sender_id = "wechat:system"
                if not sender_id and username.endswith('@chatroom'):
                    sender_id = recover_group_sender(raw_content, message_type, known_senders)
                if not sender_id:
                    raise ExportError(
                        f"{path.name} 的消息 {local_id} 无法解析发言人；已停止，避免合并错人。"
                    )
                timestamp = int(timestamp)
                # Do not silently turn a millisecond value into a far-future date.
                if not 0 <= timestamp <= 253402300799:
                    raise ExportError(f"消息 {local_id} 的时间戳不是有效的 Unix 秒值。")
                mapped_type = TYPE_MAP.get(message_type, 99)
                content = None
                if message_type in (1, 34, 49, 51, 10000, 10002):
                    content = decode_content(raw_content)
                    # WeChat group text may start with the sender ID and a newline.
                    if username.endswith("@chatroom") and content:
                        for prefix in (sender_id + ":\n", sender_id + ":\r\n"):
                            if content.startswith(prefix):
                                content = content[len(prefix):]
                                break
                    if message_type == 34:
                        content = voice_message(content)
                    elif message_type == 49:
                        mapped_type, content = app_message(raw_type, content)
                elif message_type == 50:
                    content = call_message(raw_content, platform_message_id)
                name = "系统消息" if sender_id == "wechat:system" else display_name(contacts, sender_id)
                message = {"platformMessageId": platform_message_id, "sender": sender_id, "accountName": name, "timestamp": timestamp,
                           "type": mapped_type, "content": content}
                if server_id and str(server_id) != "0":
                    key = str(server_id)
                    if key in server_ids:
                        raise ExportError(f"检测到重复 server_id（{path.name}，消息 {local_id}），请先核对数据库。")
                    server_ids.add(key)
                messages.append(message)
                if sender_id not in members:
                    members[sender_id] = {
                        "platformId": sender_id,
                        "accountName": name,
                    }
    if not found_tables:
        raise ExportError("数据库中没有这个会话的消息表，可能该会话尚未同步到 Mac。")
    messages.sort(key=lambda message: message["timestamp"])
    if not messages:
        raise ExportError("找到会话表，但没有消息。")
    return {
        "chatlab": {"version": "0.0.2", "exportedAt": int(datetime.datetime.now(datetime.timezone.utc).timestamp()),
                    "generator": "local-mac-wechat-chatlab-bridge"},
        "meta": {"name": display_name(contacts, username), "platform": "wechat",
                 "type": "group" if username.endswith("@chatroom") else "private",
                 "groupId": username} if username.endswith("@chatroom") else
                {"name": display_name(contacts, username), "platform": "wechat", "type": "private"},
        "members": list(members.values()),
        "messages": messages,
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="将已解密的 Mac 微信 4.x 数据库导出为 ChatLab JSON。")
    parser.add_argument("--db-dir", required=True, type=Path, help="decrypted 目录")
    parser.add_argument("--list", action="store_true", help="列出联系人/群；不代表它们一定有本机消息")
    parser.add_argument("--chat", help="会话备注、昵称或完整微信账号 ID")
    parser.add_argument("--output", type=Path, help="输出 JSON 路径；已有文件不会覆盖")
    args = parser.parse_args()
    try:
        contacts = contacts_at(args.db_dir)
        if args.list:
            for username in sorted(contacts):
                kind = "群聊" if username.endswith("@chatroom") else "联系人"
                print(f"{kind}\t{display_name(contacts, username)}\t{username}")
            return
        if not args.chat or not args.output:
            parser.error("导出需要同时提供 --chat 和 --output，或者使用 --list。")
        username = choose_chat(args.chat, contacts)
        data = export_chat(args.db_dir, username, contacts)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        print(f"已生成：{args.output.resolve()}")
        print(f"消息：{len(data['messages'])} 条；发言账号：{len(data['members'])} 个（含系统账号，如有）")
        print("仅包含当前已解密数据库中的记录；没有导出图片、语音或视频文件。")
    except (ExportError, sqlite3.Error, FileExistsError, OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
