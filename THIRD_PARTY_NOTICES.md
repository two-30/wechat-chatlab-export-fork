# 来源、致谢与依赖

本仓库将本地导出实践整理为通用教程和脚本，没有附带微信应用、第三方数据库、真实聊天数据或上游 Git 历史。

## 参考项目

- [ydotdog/wechat-export-macos](https://github.com/ydotdog/wechat-export-macos)，参考版本 `42632957b185fb332186c2aa3b8b91ce104c566a`：macOS 微信数据库与导出流程参考，上游许可证为 WTFPL v2。本仓库没有打包其扫描器或完整源码；当前教程采用本仓库的 LLDB 捕获及 SQLCipher 快照恢复脚本。
- [Evanyuan-builder/wechat-4.1.10-macos-key](https://github.com/Evanyuan-builder/wechat-4.1.10-macos-key)：CommonCrypto 调用处观察数据库密钥这一适配思路的参考；未打包其源码。
- [ChatLab 标准格式文档](https://docs.chatlab.fun/standard/chatlab-format)：输出结构参考 v0.0.2。ChatLab 为独立项目，本仓库不代表其官方维护者。
- [SQLCipher API 文档](https://www.zetetic.net/sqlcipher/sqlcipher-api/)：原始密钥与显式 salt、`cipher_integrity_check`、`sqlcipher_export`。
- [SQLite WAL 文档](https://www.sqlite.org/wal.html)：WAL 与数据库文件共同构成当前数据库状态的说明。

## 运行时依赖

- Python 标准库：配置、SQLite 读取、XML 与 JSON 解析。
- [python-zstandard](https://github.com/indygreg/python-zstandard)：解压 Zstandard 消息正文，适用其上游许可证。
- SQLCipher 命令行：恢复加密数据库副本，适用所安装版本的许可证。
- Apple Command Line Tools / LLDB：本机调试器，适用 Apple 对应条款。
- Homebrew：教程使用的安装工具；不在仓库中分发。
- [silk-python / pysilk](https://github.com/synodriver/pysilk)：可选语音解码依赖，通过其 SILK 编解码绑定处理腾讯 SILK V3，适用其上游及所含编解码器的许可证；不在仓库中分发源码或二进制。
- [FFmpeg](https://ffmpeg.org/)：可选 MP3 转换和重解码校验依赖，使用所安装构建提供的 `libmp3lame`，适用相应构建及编码器许可证；不在仓库中分发。

仓库的 `LICENSE` 使用 WTFPL v2。许可证正文中的 Sam Hocevar 是许可证文本作者，不是本项目或微信导出工具的作者署名。
