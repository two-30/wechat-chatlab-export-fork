# 微信聊天记录 → ChatLab（macOS）

把本机 Mac 微信数据库中的单聊或群聊转换成 ChatLab Format，保留可识别的通话结果、通话时长和每条语音的时长。

这是一个社区教程与脚本集合。适用于本人或已获授权的本机账号；与腾讯、微信、ChatLab 官方无隶属关系。仓库示例全部为合成数据。

**从这里开始：[完整操作教程](docs/tutorial.md)。**

## 能做什么

| 内容 | 支持情况 |
|---|---|
| 单聊、群聊 | 按准确名称或账号 ID 导出本机已有记录 |
| 文本、时间、发言人 | 保留；不同消息库分别解析发言人映射 |
| 消息 ID | 优先保留服务器 ID；缺失时生成包含库名、表名和本地 ID 的稳定标识 |
| 通话 | 解析中文显示状态和 `通话时长/通话中断 mm:ss`、`hh:mm:ss` |
| 每条语音时长 | 从 `voicemsg@voicelength` 提取毫秒值，同时输出秒值 |
| 语音消息文件 | 独立命令导出本机已有原始 SILK，可选生成 MP3、校验值与离线播放索引 |
| 图片、视频与其他附件 | 不导出；不做语音转文字，也不生成通话录音 |
| 月度通话报告 | 按北京时间、通话标识去重，生成 Markdown、JSON 和只读 SQL |
| 手机尚未同步到 Mac 的记录 | 无法凭本机数据库补出 |

通话和语音时长写进消息正文，分别附带 `callDetails=`、`voiceDetails=` JSON，便于显示与查询。它们是本项目的正文约定，并非 ChatLab 标准新增的顶层字段。具体展示和 AI 查询能力取决于 ChatLab 版本与所选模型工具。

需要可播放的语音文件，请阅读[语音文件导出教程](docs/voice-export.md)。这条路径需要额外捕获媒体库密钥并用 `snapshot --include-media` 建立快照；ChatLab JSON 本身不内嵌音频，也不会自动关联这些本地文件。

## 适用范围

- 已有实践环境：macOS 15、Apple Silicon、微信 4.2 系列、Python 3.9。该组合的经验不能保证所有补丁版本都适用。
- 密钥捕获脚本仅支持 **arm64** 微信进程。Intel、Rosetta、Windows、手机端不在这套捕获流程的适配范围内。
- 转换器读取特定的微信 4.x SQLite 表结构；结构不同会报错，需要单独适配。
- 消息存在于本机不等于手机端历史完整；完整性校验只能验证数据库结构，不能证明历史聊天没有缺失。

## 两条使用路径

已有兼容的解密数据库，可以跳到教程第 6 步：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
umask 077
python scripts/wechat_to_chatlab.py \
  --db-dir "/path/to/decrypted" \
  --chat "示例联系人" \
  --output "$HOME/WeChat-ChatLab-private/exports/example.chatlab.json"
```

尚未导出，则按教程完成：环境准备 → 备份与签名 → 本地密钥捕获 → 退出微信 → DB/WAL 快照 → 副本恢复与校验 → 转换与导入。

修改微信签名会改变应用的签名状态，可能影响系统权限或后续更新；先备份应用，再按教程操作。整个流程不要求关闭 SIP，也不会上传聊天内容或密钥。

## 使用 AI Agent 辅助操作

本项目也可以借助 **AI Agent** 完成。将仓库放到自己的电脑上，在具备本地文件和终端操作能力的 Agent 中打开项目，并让它阅读本 README 和[完整教程](docs/tutorial.md)，即可协助检查环境、安装依赖、配置路径、排查错误、执行导出转换，以及核验通话和语音时长。实际可执行的步骤取决于 Agent 的工具能力与本机权限。

可以直接使用下面的任务提示：

```text
请先阅读 README.md 和 docs/tutorial.md，协助我在本机完成微信聊天记录导出与 ChatLab 转换。
先检查系统架构、微信版本、依赖和当前进度，再按教程逐步操作，不要重复已经完成的步骤。
把配置、密钥、数据库、日志和真实聊天导出保存在仓库外的私有目录。
需要管理员密码或系统授权时，由我在本机界面完成；不要回显或上传密钥和真实聊天内容。
完成后核验数据库完整性、消息范围、通话详情和语音时长，并说明无法确认或未同步的数据。
```

建议让 Agent 每步检查执行结果后再继续。反馈问题时仅提供脱敏错误信息；使用云端模型时，注意 Agent 读取并发送给模型的内容也会进入相应服务的处理流程。

## 后续分析：通过 ChatLab MCP 接入 AI

将导出的 JSON 导入 ChatLab 后，还可以通过 **ChatLab MCP** 连接支持 MCP 的 AI 客户端，让 AI 按需调用会话查询、消息检索、活跃度统计和只读 SQL 等工具，继续分析聊天记录。

例如，可以让 AI 总结某段时间的讨论主题、比较每月聊天活跃度，或读取本项目导出的 `callDetails=`、`voiceDetails=`，统计通话和语音消息时长。精确统计应先查看数据库结构，再查询完整范围；未知时长单独列出，不能当作零。

使用支持 MCP 的 ChatLab 版本，在设置中查看 MCP 接入配置，并按 AI 客户端的要求添加服务。具体入口、连接方式和可用工具以使用版本为准；也可参考官方的[外部 AI 代理分析指南](https://docs.chatlab.fun/ai/external-agent)与 [API 文档](https://docs.chatlab.fun/standard/chatlab-api)，新版外部代理流程也提供 CLI 接入方式。

连接后可这样提问：

```text
请先列出可用会话，确认我要分析的“示例联系人”，再查看数据库结构。
从第一条消息开始，按北京时间逐月统计聊天消息数、可核验通话总时长和语音消息总时长。
通话从 type=23 正文的 callDetails= 读取，按 callId 去重并取最大已知时长；
语音从 type=2 正文的 voiceDetails= 读取，按整数毫秒求和。
未知时长单独列出，并说明查询范围、统计口径和数据缺失情况。
```

使用云端模型时，提供给 AI 的工具查询结果会进入相应模型服务的处理流程，请按需配置脱敏规则。MCP 不能补出本机未同步的记录或原消息没有保存的时长。

## 仓库结构

```text
docs/tutorial.md                 完整步骤与排障
docs/data-fields.md              通话、语音字段和统计口径
docs/publishing.md               脱密及发布检查
scripts/configure_wechat_export.py 选择本机账号，写入私有配置
scripts/capture_verified_keys.py LLDB arm64 密钥捕获与 HMAC 验证
scripts/decrypt_snapshot.py      离线 DB/WAL 副本恢复与校验
scripts/wechat_to_chatlab.py     只读转换器
scripts/build_call_report.py    月度通话核验
scripts/export_voice_files.py   原始 SILK 导出、可选 MP3 转换与校验
scripts/voice_index.html        本地语音分页播放索引模板
scripts/check_public_tree.py    发布目录检查
examples/synthetic.chatlab.json 合成示例
tests/                          合成测试，不连接微信
```

本地配置、密钥、数据库和聊天导出应放在仓库之外。`.gitignore` 只是一层辅助保护，不会清理已经提交的文件；发布前请运行目录检查并检查 Git 暂存区。

## 验证与贡献

```bash
python -m unittest discover -s tests -v
python scripts/check_public_tree.py
```

语音转换集成测试需要先安装 `requirements-voice.txt` 和 FFmpeg，测试音频在临时目录现场合成。未安装时只跳过这两项可选转换测试；默认 SILK 导出测试仍执行。CI 会安装语音依赖并运行转换测试。媒体库 WAL 恢复测试沿用可选 SQLCipher 环境。

测试使用合成 SQLite 数据，覆盖群发言人映射、压缩正文、通话状态、跨月去重、语音时长和缺失值。安装 SQLCipher 后还会运行真正的加密 DB + WAL 恢复测试；未安装时该项跳过。测试不会启动或连接微信。合成示例已在本机 ChatLab 原生解析器中核验消息类型、正文与消息 ID，仍建议在自己的版本中先做少量导入检查。

欢迎提交版本兼容性反馈与合成复现样本。请勿在 issue、PR、截图或日志中附上真实密钥、账号 ID、联系人列表或聊天正文。

## 来源与许可证

参考与致谢见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本仓库按 [WTFPL v2](LICENSE) 发布。依赖和外部项目各自适用原许可证；本项目许可证不授予对他人聊天数据的使用权。
