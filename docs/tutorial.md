# 从 Mac 微信导出到 ChatLab

本教程处理本机已存在的聊天记录。请使用本人或已获授权的账号，所有真实数据均保存在仓库外的私有目录。

需要语音文件时，同时参考[语音导出教程](voice-export.md)：在密钥捕获和快照阶段启用 `--include-media`，再运行独立语音导出命令。下文默认流程只导出聊天 JSON 与时长。

命令默认在终端运行。只有标注为 `lldb` 的代码块需要在 LLDB 提示符下输入。`sudo` 密码在终端输入时不会显示字符。

## 1. 下载工具并准备环境

从本仓库的 GitHub 页面选择 **Code → Download ZIP** 并解压，或复制页面上的仓库地址使用 `git clone`。以下命令先进入解压后的仓库根目录：

```bash
cd "/path/to/wechat-chatlab-export"
REPO="$PWD"
WORK="$HOME/WeChat-ChatLab-private"
umask 077
mkdir -p "$WORK"
chmod 700 "$WORK"
```

`REPO` 是公开代码目录；`WORK` 是私有工作目录。后续命令在同一个终端窗口中执行。新开窗口时，需要重新设置这两个变量，并重新激活虚拟环境。

确认是 Apple Silicon 原生终端：

```bash
uname -m
xcrun --find lldb
python3 --version
```

`uname -m` 应输出 `arm64`。如果缺少 Apple 命令行工具，运行下面命令，并等系统安装完成后再继续：

```bash
xcode-select --install
```

准备 Python 环境：

```bash
python3 -m venv "$REPO/.venv"
source "$REPO/.venv/bin/activate"
python -m pip install -r "$REPO/requirements.txt"
```

再安装 SQLCipher。已有 Homebrew 时：

```bash
brew install sqlcipher
command -v sqlcipher
```

没有 Homebrew，请先按 [Homebrew 官方网站](https://brew.sh/)的说明安装。不要直接执行来历不明的安装脚本。

依赖用途：`zstandard` 解压消息正文；SQLCipher 在副本中恢复数据库；LLDB 捕获本机微信进程使用的数据库密钥。Homebrew 可能同时安装 OpenSSL 等 SQLCipher 所需依赖。这些是导出工具的依赖，ChatLab 读取已生成的 JSON 不需要这些导出工具。

## 2. 选择本机账号，备份并重新签名微信

先确认要导出的账号已经在本机登录，所需历史记录已经同步。然后使用微信菜单退出，或按 **Command + Q**。关闭聊天窗口不等于退出进程。

选择账号并创建私有配置：

```bash
python "$REPO/scripts/configure_wechat_export.py" "$WORK"
```

多个账号时，按提示选择。若微信修改过存储位置，可显式指定：

```bash
python "$REPO/scripts/configure_wechat_export.py" "$WORK" \
  --db-dir "/path/to/xwechat_files/your-account/db_storage"
```

两条配置命令选择一种即可；脚本不会覆盖已有 `config.json`。配置失败时不要继续。配置里包含真实账号路径，不能上传到 GitHub。

备份原应用。先确认下面的备份目录尚不存在：

```bash
test ! -e "$WORK/WeChat-before-export.app" && \
  ditto /Applications/WeChat.app "$WORK/WeChat-before-export.app"
```

若备份已经存在，请确认它是完整的原应用，或换一个全新的备份路径再执行。没有完成备份就不要继续。备份会占用额外磁盘空间，不属于公开仓库。

在 **系统设置 → 隐私与安全性 → App 管理**中，允许当前使用的终端修改其他应用。系统版本不同，名称或入口可能略有差异。然后运行：

```bash
sudo codesign --force --sign - /Applications/WeChat.app
codesign --display --verbose=2 /Applications/WeChat.app
codesign --verify --deep --strict /Applications/WeChat.app
```

只有在签名与验证均成功后继续。`--deep` 在这里仅用于验证；本教程不使用递归重签名。重新签名会改变微信的签名状态，可能导致系统重新询问权限，或影响启动、更新。遇到无法解决的问题时，可从备份恢复应用或重新安装官方微信；不要删除微信用户数据目录。

**常见错误：**

- `Operation not permitted`：检查微信是否完全退出、终端是否已获 App 管理权限。修改权限后，必要时重启终端并重新设置 `REPO`、`WORK`。仅输入管理员密码不一定足够。
- `internal error in Code Signing subsystem`，提到内嵌 `WeChatAppEx.app`：如果此前使用了 `codesign --deep` 重签名，停止重复递归签名；恢复干净应用后，按上面的普通签名方法处理。
- 数据目录读取被系统拒绝：按 macOS 提示授予当前终端访问相应文件的权限。权限仍无法解决时，保留错误信息排查，不要关闭 SIP 或盲目递归修改系统权限。

## 3. 用 LLDB 捕获经过验证的数据库密钥

这一步会调试微信进程，可能使微信短暂停顿。只在本机操作，密钥文件不要分享。

本脚本读取 arm64 CommonCrypto 调用参数，将候选 AES 密钥与数据库第一页的 HMAC 比对。只把匹配成功的密钥写入 `$WORK/all_keys_compat.json`，不打印候选密钥。适配依赖微信内部实现，版本变化可能导致捕获失败。

为避免手工填写绝对路径，先生成一个仅包含本地路径的 LLDB 启动文件：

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
    'verified_key_capture ' + json.dumps(str(work), ensure_ascii=False),
]
(work / 'capture.lldb').write_text('\n'.join(commands) + '\n', encoding='utf-8')
print('已生成私有 LLDB 启动文件。')
PY
```

确认微信仍处于退出状态，使用 LLDB 启动它：

```bash
lldb --arch arm64 -s "$WORK/capture.lldb" \
  /Applications/WeChat.app/Contents/MacOS/WeChat
```

看到脚本已装好钩子的提示后，在 `(lldb)` 后输入：

```lldb
run
```

微信打开后正常登录，进入目标聊天，翻动少量历史消息；必要时切换到另一个有历史记录的聊天。终端会显示已验证的数据库数量，不显示密钥。

可以在另一个终端查看状态：

```bash
cat "$HOME/WeChat-ChatLab-private/verified-key-status.json"
```

若使用了自定义 `WORK`，上面也要换成自己的私有目录。`ready: true` 表示当前配置下联系人库和消息分库的密钥已齐。钩子在齐全后会关闭，但调试器仍连接着，必须完成下面的脱离步骤。

完成后切回运行 LLDB 的终端，按 **Control + C**，再输入：

```lldb
verified_key_stop
process detach
quit
```

`process detach` 成功才表示微信已脱离调试器。已经验证的密钥保存在本地文件中。

**如果微信卡住或捕获没有进展：**

1. 不要继续反复点击微信。回到 LLDB 终端，按 Control + C。
2. 执行 `verified_key_stop`，再 `process detach`、`quit`。
3. 微信若仍无响应，先尝试正常退出；必要时使用系统“强制退出”，再正常启动检查。
4. `ready` 仍为 false 时，先核对账号、版本、架构和是否完成登录。当前脚本不保证适配所有微信版本，密钥未齐就不要继续解密。

脚本会在回调中检查约 180 秒或 10,000 个不同候选指纹的上限，达到后停用钩子。它不是后台定时器，不会自动脱离调试器，也不保证微信全程流畅。没有匹配结果时不要盲目扩大扫描范围。

## 4. 退出微信，创建 DB + WAL 快照

从调试器脱离后，正常退出微信。运行：

```bash
python "$REPO/scripts/decrypt_snapshot.py" snapshot --project-dir "$WORK"
```

脚本复制联系人库、消息分库以及各自存在的 `-wal`，检查复制前后文件是否变化，并记录快照文件 SHA-256。它不复制 `-shm`：恢复时在新的工作副本上重建共享内存状态。

**WAL 不能随意丢弃。** 最新的已提交消息可能仍在 WAL 中；即使退出微信，WAL 也不一定消失。只解密 `.db` 或手工拼接 WAL 都可能漏记录或得到不一致的状态。

看到“快照完成”之后，可以重新打开微信。后续解密只使用离线副本，不需要保持微信关闭。快照未完成或提示源文件变化时，保持微信退出后重试，不使用失败的快照。

## 5. 在副本中恢复、解密并校验

```bash
python "$REPO/scripts/decrypt_snapshot.py" decrypt --project-dir "$WORK"
```

脚本找到 PATH 中的 `sqlcipher`，在新建的工作副本上读取 DB 与 WAL、执行 checkpoint，再导出明文 SQLite。每个库须通过 SQLCipher 页校验和 SQLite `integrity_check`；失败时停止。

密钥通过子进程标准输入传给 SQLCipher，不出现在命令行参数里。快照、工作副本、明文库和运行日志都属于私有数据。明文库默认在 `$WORK/decrypted`。

若无法找到 SQLCipher：

```bash
python "$REPO/scripts/decrypt_snapshot.py" decrypt --project-dir "$WORK" \
  --sqlcipher "/path/to/sqlcipher"
```

重复执行不会覆盖已有明文库。想重做一次时指定新输出目录：

```bash
python "$REPO/scripts/decrypt_snapshot.py" decrypt --project-dir "$WORK" \
  --output "$WORK/decrypted-new"
```

后续转换时对应修改 `--db-dir`。脚本保留快照和工作副本，便于核验，因此可能占用原库数倍的空间。不要为节省空间而在未验证导出前删除唯一副本。

## 6. 导出指定单聊或群聊

先列出名称和 ID。输出包含个人联系人信息，不要截图公开：

```bash
python "$REPO/scripts/wechat_to_chatlab.py" \
  --db-dir "$WORK/decrypted" --list
```

导出单聊：

```bash
python "$REPO/scripts/wechat_to_chatlab.py" \
  --db-dir "$WORK/decrypted" \
  --chat "示例联系人" \
  --output "$WORK/exports/private-chat.chatlab.json"
```

导出群聊：

```bash
python "$REPO/scripts/wechat_to_chatlab.py" \
  --db-dir "$WORK/decrypted" \
  --chat "示例群聊" \
  --output "$WORK/exports/group-chat.chatlab.json"
```

将示例名称替换为 `--list` 中的准确备注、昵称或 ID。重名时必须使用 ID。已有输出文件不会被覆盖，换一个输出文件名即可。

转换器会逐库解析 `Name2Id`，恢复可识别的群发言人元数据；如果无法确认发言人、遇到不兼容结构、重复服务器消息 ID 或不明编码，会报错停止，避免静默漏消息。

语音时长、通话详情自动包含在新导出的 JSON 里，无须额外开关。语音时长不是语音转写，图片/音视频消息也不代表已导出对应媒体文件。部分未适配消息可能保留原始正文或 XML，真实导出文件仍包含敏感信息。

## 7. 导入 ChatLab 并分析

打开 ChatLab，在其导入入口选择新生成的 ChatLab JSON。第一次先导入为独立会话，检查首尾日期、消息数量、通话和语音示例。界面入口随版本可能变化，以安装版本为准。

如果旧版导出把通话正文置空，重新生成的详情不会自动补进原会话；直接合并旧数据可能出现重复或沿用旧内容。建议把新版导出作为独立会话核验后再处理旧数据。

本项目用消息正文承载时长，因此能否显示专门的时长徽标、AI 是否默认读取非文本消息，取决于 ChatLab 的实现。AI 得不到时长时，先检查 JSON 对应记录有没有 `callDetails=` / `voiceDetails=`，再检查 AI 是否读取了 `type=23` / `type=2` 的正文。

### 每个月累计打电话多久

先在本地生成可复核报告：

```bash
python "$REPO/scripts/build_call_report.py" \
  "$WORK/exports/private-chat.chatlab.json" \
  --output-dir "$WORK/reports"
```

报告包含逐月表、汇总 JSON、SQL 和 AI 提问模板。月份按北京时间；同一 `callId` 的多个结果只取最大已知时长，按这组最早消息时间归月。缺失时长不能按 0 秒计算，取消、拒接等消息不能直接当作接通次数。详见 [字段和统计口径](data-fields.md)。

可以给 ChatLab AI：

```text
请从本会话第一条记录开始，按北京时间逐月统计通话。
读取 type=23 正文中 callDetails= 后的 JSON，按 callId 去重；
同一 callId 取最大已知 durationSeconds，按该组最早消息时间归月。
分别列出通话消息条数、有时长通话数、可核验累计时长、未知时长记录数。
durationSeconds=null 表示未知，不得算成零；取消、未应答、拒接不能算作接通。
补齐所有月份，并标注没有导入任何消息的月份。
先查 schema，再用只读查询精确求和；当前工具不能查询时请说明。
```

### 每条语音时长与每月语音总时长

```text
请读取 type=2 正文中 voiceDetails= 后的 JSON。
逐条展示发送时间、发言人、durationMilliseconds 与 durationSeconds；
再按北京时间逐月统计可确认的语音条数与累计毫秒数，最后换算为秒。
durationKnown=false 的记录单独计为未知，不能按零秒补齐。
不要把 length 文件字节数当成时长，也不要把语音消息时长与通话时长混合。
```

## 8. 保存与公开边界

私有目录中可能有应用备份、密钥、加密库、明文库、日志和聊天导出；这些都不应进入开源仓库。分析完成后如何保留由你自行决定，本教程没有自动清理步骤。

公开前按 [发布检查](publishing.md)操作。需要分享问题时，请用合成数据库或删去真实内容的最小样本复现；不要直接上传自己的聊天 JSON、数据库或整个项目工作目录。
