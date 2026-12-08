# 导出语音文件

此流程导出指定单聊或群聊在本机媒体库中已有的语音消息，保留原始腾讯 SILK V3，可选生成 MP3。它不下载远端语音、不做语音转文字，也不生成通话录音。图片、视频和其他附件仍不在导出范围内。

先完成[完整教程](tutorial.md)中的环境准备、账号配置、应用备份与签名。`REPO` 是仓库路径，`WORK` 是仓库外的私有工作目录；真实音频、数据库和索引不得提交到仓库。

## 1. 捕获媒体库密钥

默认聊天导出只要求联系人库和消息分库密钥齐全。语音文件还需要 `message/media_*.db`；即使原来的状态显示 `ready: true`，也不能据此判断媒体库密钥齐全。

生成包含媒体库选项的 LLDB 启动文件：

```bash
python - "$REPO" "$WORK" <<'PY'
import json
import os
from pathlib import Path
import sys

os.umask(0o077)
repo, work = (Path(value).resolve() for value in sys.argv[1:])
commands = [
    'command script import ' + json.dumps(str(repo / 'scripts/capture_verified_keys.py'), ensure_ascii=False),
    'verified_key_capture --include-media ' + json.dumps(str(work), ensure_ascii=False),
]
(work / 'capture-voice.lldb').write_text('\n'.join(commands) + '\n', encoding='utf-8')
PY
```

退出微信后，按完整教程通过 LLDB 启动，改用这个启动文件：

```bash
lldb --arch arm64 -s "$WORK/capture-voice.lldb" \
  /Applications/WeChat.app/Contents/MacOS/WeChat
```

在 LLDB 中运行 `run`，正常登录并打开目标聊天，必要时播放本机已有语音。此时 `ready: true` 才表示联系人、消息和全部媒体分库的密钥都通过 HMAC 验证。已有密钥会重新验证后复用，不需要重新签名已完成签名的微信。

完成后按教程停止钩子、`process detach` 并退出 LLDB；不要在调试器仍连接时创建快照。若未捕获齐全，先处理账号、版本或未加载的数据库，不要跳过检查。

## 2. 快照和解密

完全退出微信，再创建包含媒体库及 WAL 的一致快照：

```bash
python "$REPO/scripts/decrypt_snapshot.py" snapshot \
  --project-dir "$WORK" --include-media
python "$REPO/scripts/decrypt_snapshot.py" decrypt \
  --project-dir "$WORK" --output "$WORK/decrypted-with-media"
```

`--include-media` 仅用于 `snapshot`；解密命令按清单自动恢复全部数据库。媒体库不存在或其密钥不齐时，快照命令停止。已有解密目录不会覆盖；`decrypted-with-media` 也必须使用尚未存放明文库的新目录。

旧快照不包含媒体库时，需要重新创建快照。不要把不同账号或不同时间的明文媒体库和消息库混在一起。快照完成后可以重新打开微信，后续均在离线副本上操作。

## 3. 导出原始 SILK

```bash
python "$REPO/scripts/export_voice_files.py" \
  --db-dir "$WORK/decrypted-with-media" \
  --chat "示例联系人" \
  --output-dir "$WORK/exports/example-voice"
```

会话选择与聊天导出相同：使用准确备注、昵称或账号 ID，重名须使用 ID。群聊同样支持。命令只读查询当前会话，并按服务器消息 ID 关联 `VoiceInfo`；每个媒体分库独立解析 `Name2Id`。默认导出不依赖 SILK 解码器或 FFmpeg。

## 4. 同时生成 MP3

```bash
python -m pip install -r "$REPO/requirements-voice.txt"
brew install ffmpeg
python "$REPO/scripts/export_voice_files.py" \
  --db-dir "$WORK/decrypted-with-media" \
  --chat "示例联系人" \
  --output-dir "$WORK/exports/example-voice-with-mp3" \
  --mp3 --workers 4
```

`--workers` 是并行任务数，默认 4，必须是正整数。输出目录必须在仓库之外且尚不存在，命令不覆盖旧导出。依赖安装需要网络，语音解码和转换均在本机完成，不上传音频。

每条 SILK 解码为 24 kHz、单声道、16 位 PCM，再转换为 48 kbps MP3；转换后重新解码 MP3，验证样本数与 SILK 解码结果一致。MP3 是便于播放的有损版本，原始 SILK 字节保持不变。

## 5. 查看结果与完整性

输出目录结构：

```text
index.html           无需联网的分页索引，可按月份、发言人、日期筛选
index.json           逐条状态、时间、发言人、原始文件 SHA-256；可选 MP3 校验信息
silk/YYYY-MM/*.silk  按北京时间归月的原始语音
mp3/YYYY-MM/*.mp3    使用 --mp3 时生成
```

打开 `index.html` 浏览；MP3 可以直接播放。复制或压缩导出时请保留整个目录的相对路径。仅导出 SILK 时，页面提供原文件下载，不承诺浏览器支持 SILK 播放。

退出码与报告：

| 退出码 | 含义 |
|---|---|
| 0 | 当前快照中的所有目标语音已导出，`complete=true` |
| 2 | 处理完成但存在缺失，`complete=false`；已找到的文件仍保留 |
| 1 | 配置、数据库、重复 ID、格式或转换失败；本次未生成完成索引 |

逐条 `status` 为 `exported`、`missing_media`（媒体库无对应记录）、`empty_media`（记录没有音频）、`no_server_id`（消息缺少服务器 ID）。没有服务器 ID 时不按本地 ID、时间或时长猜测关联。重复媒体 ID、未知编码或不兼容表结构会停止，而不是任意取一条。

失败可能留下部分原始文件或 MP3，不代表任务完成；检查错误后换新目录重试。命令不删除已有结果。`index.json` 的 `requested/exported/missing` 可用于核对数量；其中的文件路径都是相对于输出目录的路径。

`recordedMilliseconds` 来自消息中的 `voicelength`，缺失时为 null；`decodedMilliseconds` 是可选 MP3 流程实际解码得到的时长。两者可能略有差异，工具分别保留，不补静音或裁剪来强行对齐。完整导出只证明当前快照内的目标消息均有音频，不能证明手机历史完整。
