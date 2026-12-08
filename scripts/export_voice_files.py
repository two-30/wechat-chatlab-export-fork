#!/usr/bin/env python3
"""从已解密的消息库和媒体库导出指定会话的语音，不读取在线数据库。"""
import argparse
import concurrent.futures
from contextlib import closing
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from wechat_to_chatlab import ExportError, choose_chat, connect_readonly, contacts_at, export_chat

ZONE = datetime.timezone(datetime.timedelta(hours=8))
SAMPLE_RATE = 24000


def media_for_chat(root, username, messages):
    paths = sorted((root / 'message').glob('media_[0-9]*.db'))
    if not paths:
        raise ExportError('没有已解密的媒体库，请用 --include-media 捕获密钥并重新创建快照。')
    wanted = {message['platformMessageId'] for message in messages}
    found = {}
    for path in paths:
        with closing(connect_readonly(path)) as db:
            # Name2Id 的 rowid 仅在当前媒体分库内有效；还须限制准确会话。
            rows = db.execute('SELECT v.svr_id, v.voice_data FROM VoiceInfo v '
                              'JOIN Name2Id n ON v.chat_name_id=n.rowid WHERE n.user_name=?', (username,))
            for server_id, blob in rows:
                identifier = str(server_id)
                if identifier not in wanted:
                    continue
                if identifier in found:
                    raise ExportError('媒体库存在重复语音消息 ID，已停止；请核对快照。')
                if blob and not blob.startswith(b'\x02#!SILK_V3'):
                    raise ExportError('目标语音不是已支持的腾讯 SILK V3 格式，已停止。')
                found[identifier] = blob
    return found


def convert_mp3(blob, target, ffmpeg):
    import pysilk
    pcm = io.BytesIO()
    try:
        pysilk.decode(io.BytesIO(blob), pcm, SAMPLE_RATE)
    except pysilk.SilkError as error:
        raise ExportError('SILK 解码失败，未生成完成报告。') from error
    decoded = pcm.getvalue()
    if not decoded or len(decoded) % 2:
        raise ExportError('SILK 解码未得到有效的 16 位 PCM。')
    subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-threads', '1',
                    '-f', 's16le', '-ar', str(SAMPLE_RATE), '-ac', '1', '-i', 'pipe:0',
                    '-c:a', 'libmp3lame', '-b:a', '48k', '-threads', '1', '-n', str(target)],
                   input=decoded, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    check = subprocess.run([ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-threads', '1',
                            '-i', str(target), '-f', 's16le', '-ar', str(SAMPLE_RATE), '-ac', '1', 'pipe:1'],
                           capture_output=True, check=True)
    if len(check.stdout) != len(decoded):
        raise ExportError('MP3 重解码样本数与 SILK 解码结果不一致。')
    return len(decoded) * 1000 / (SAMPLE_RATE * 2)


def export_one(index, message, media, output, ffmpeg):
    identifier = message['platformMessageId']
    stamp = datetime.datetime.fromtimestamp(message['timestamp'], ZONE)
    detail = json.loads(message['content'].split('voiceDetails=', 1)[1])
    row = {'sequence': index, 'messageId': identifier, 'sender': message['accountName'],
           'time': stamp.isoformat(sep=' '), 'recordedMilliseconds': detail['durationMilliseconds']}
    # 没有服务器 ID 时，不凭 local_id/时间猜测媒体关联。
    if identifier.startswith('wechat-local:'):
        return dict(row, status='no_server_id')
    if identifier not in media:
        return dict(row, status='missing_media')
    blob = media[identifier]
    if not blob:
        return dict(row, status='empty_media')
    # 文件名不使用昵称、账号或消息正文；序号在本次导出内唯一。
    stem = f'{stamp:%Y-%m}/{stamp:%Y%m%d_%H%M%S}_{index:06d}'
    silk = output / 'silk' / (stem + '.silk')
    silk.parent.mkdir(parents=True, exist_ok=True)
    with silk.open('xb') as stream:
        stream.write(blob)
    row.update(status='exported', silk=silk.relative_to(output).as_posix(), silkBytes=len(blob),
               silkSha256=hashlib.sha256(blob).hexdigest())
    if ffmpeg is not None:
        mp3 = output / 'mp3' / (stem + '.mp3')
        mp3.parent.mkdir(parents=True, exist_ok=True)
        duration = convert_mp3(blob, mp3, ffmpeg)
        row.update(mp3=mp3.relative_to(output).as_posix(), decodedMilliseconds=duration,
                   mp3Sha256=hashlib.sha256(mp3.read_bytes()).hexdigest(), mp3DecodeVerified=True)
    return row


def export_voices(root, chat, output, mp3=False, workers=4):
    root, output = root.resolve(), output.resolve()
    repository = Path(__file__).resolve().parents[1]
    if output == repository or repository in output.parents:
        raise ExportError('真实语音输出必须放在仓库之外。')
    if workers < 1:
        raise ExportError('--workers 必须是正整数。')
    ffmpeg = None
    if mp3:
        try:
            import pysilk
        except ImportError as error:
            raise ExportError('请先安装 requirements-voice.txt 中的可选语音依赖。') from error
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ExportError('未找到 ffmpeg，请先安装后再使用 --mp3。')
    contacts = contacts_at(root)
    username = choose_chat(chat, contacts)
    document = export_chat(root, username, contacts)
    messages = [message for message in document['messages'] if message['type'] == 2]
    if not messages:
        raise ExportError('该会话在当前快照中没有语音消息。')
    media = media_for_chat(root, username, messages)
    output.mkdir(parents=True, mode=0o700)  # 已有目录不覆盖；失败后换新目录重试。
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(export_one, index, message, media, output, ffmpeg)
                   for index, message in enumerate(messages, 1)]
        rows = []
        for future in concurrent.futures.as_completed(futures):
            rows.append(future.result())
            if len(rows) % 100 == 0:
                print(f'已处理 {len(rows)}/{len(messages)} 条语音', flush=True)
    rows.sort(key=lambda row: row['sequence'])
    exported = sum(row['status'] == 'exported' for row in rows)
    report = {'requested': len(rows), 'exported': exported, 'missing': len(rows) - exported,
              'complete': exported == len(rows), 'mp3': mp3, 'voices': rows}
    with (output / 'index.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    template = Path(__file__).with_name('voice_index.html').read_text(encoding='utf-8')
    payload = json.dumps(report, ensure_ascii=False).replace('<', '\\u003c')
    with (output / 'index.html').open('x', encoding='utf-8') as stream:
        stream.write(template.replace('__VOICE_DATA__', payload))
    return report


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description='导出指定会话的原始 SILK，可选生成 MP3 和离线播放索引。')
    parser.add_argument('--db-dir', required=True, type=Path, help='包含联系人、消息及媒体分库的 decrypted 目录')
    parser.add_argument('--chat', required=True, help='准确备注、昵称或完整账号 ID；重名须使用 ID')
    parser.add_argument('--output-dir', required=True, type=Path, help='仓库外尚不存在的私有输出目录')
    parser.add_argument('--mp3', action='store_true', help='同时解码并生成 MP3，需要 silk-python 和 FFmpeg')
    parser.add_argument('--workers', type=int, default=4, help='并行任务数，默认 4')
    args = parser.parse_args()
    try:
        report = export_voices(args.db_dir.expanduser(), args.chat, args.output_dir.expanduser(), args.mp3, args.workers)
    except (ExportError, OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        print('语音导出失败：' + str(error), file=sys.stderr)
        return 1
    print(f"语音 {report['requested']} 条，已导出 {report['exported']} 条，缺失 {report['missing']} 条。")
    print('原始文件、校验值和缺失原因见输出目录的 index.json；打开 index.html 可筛选浏览。')
    return 0 if report['complete'] else 2


if __name__ == '__main__':
    sys.exit(main())
