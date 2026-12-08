# 公开仓库前检查

本仓库采用白名单整理：只包含通用代码、教程、许可证、合成示例和测试。实际导出目录不应复制进仓库。

## 本地检查

```bash
python -m unittest discover -s tests -v
python scripts/check_public_tree.py
```

检查脚本只允许预期的目录与文本文件，检查常见账号、绝对用户路径、数据库和密钥文件、私钥块以及疑似真实密钥。它是辅助检查，不能保证识别所有个人信息。

还需要人工检查：

- 文件名、教程、示例、截图中没有真实姓名、聊天名称、微信 ID、个人路径或本机统计结果。
- JSON 示例与测试数据确为人工构造，而非仅替换姓名的真实聊天。
- 没有附带 `config.json`、`all_keys*.json`、数据库、WAL、日志、应用备份或 ChatLab 用户数据库。
- 没有附带真实 SILK、MP3、PCM、WAV、语音索引或包含真实昵称和统计数的报告。音频测试须在临时目录现场合成，不提交真实语音片段。
- 没有带出原来工作目录的 `.git` 历史。`.gitignore` 不会抹掉已经进入提交历史的秘密。

## 第一次发布

在全新的干净目录中执行，先确认扫描通过：

```bash
git init
git add README.md LICENSE THIRD_PARTY_NOTICES.md requirements.txt requirements-voice.txt .gitignore \
  docs scripts tests examples .github
git diff --cached --stat
git diff --cached
```

逐项查看暂存内容，再创建提交：

```bash
git commit -m "Add macOS WeChat to ChatLab tutorial and tools"
```

在 GitHub 创建空仓库，例如 `wechat-chatlab-export`，然后使用自己仓库页面给出的远程地址设置 `origin` 并推送。这里不预填用户名、仓库归属或令牌。

若误提交过密钥，仅删除当前文件或改成 private 不足以消除历史泄露；应停止发布，处理历史与密钥暴露问题后再公开。不要把 GitHub token 放进脚本或 remote URL。
