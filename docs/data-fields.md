# 字段与统计口径

输出遵循 ChatLab Format v0.0.2 的基本结构。`platformMessageId` 作为额外消息标识输出；部分解析器会保留它，但不同版本的去重行为需实际核验。不要只用“发言人 + 秒级时间 + 消息类型”去重，同一秒可以有多条不同消息。

## 通话：`type=23`

正文包含中文说明，最后一行是 `callDetails=` 加 JSON。主要字段：

| 字段 | 含义 |
|---|---|
| `status` | `connected`、`interrupted`、`cancelled`、`rejected`、`unanswered`、`busy`、`answered_elsewhere`、`rejected_elsewhere`、`invitation_only` 等 |
| `connected` | `true` / `false` / `null`，null 代表无法确认 |
| `durationSeconds` | 从中文显示文本解析的整数秒数；无法解析则为 null |
| `durationKnown` | 是否取得可解析的时长 |
| `durationSource` | 有时长时为 `display_text` |
| `originalText` | 识别出的显示状态；无法识别时保留说明 |
| `callId` | 优先由邀请标识、或房间 ID 与 key 的组合生成哈希；不足时回退到消息标识 |
| `identitySource` | 通话去重标识的来源 |
| `sourceRoomType` | 原记录中的房间类型值；本项目不据此猜测语音/视频类别 |

不导出原始房间 key 或邀请 key。`callId` 采用哈希不是将聊天数据匿名化：真实导出的正文、账号、时间仍可能识别个人。

### 月度统计

- 有时长结果按 `callId` 分组，取最大时长；同一组按最早的消息记录时间归月。
- 回退到消息标识时，不能可靠识别跨消息的同一次通话，因此去重是基于可用元数据的结果，不能保证等同真实独立通话次数。
- 月份按 UTC+8，即北京时间；不是读取电脑当前时区。
- 没有显示时长的“其他设备接听”记录只证明有该状态，无法补出该设备上的通话时长。
- 只有通话邀请不能推断最终是否接通。
- 取消、拒接、未应答、忙线不算已接通。
- 未知时长与明确的 0 秒不同。已知时长合计是**可核验部分**，不是对完整实际通话时长的保证。
- 按记录时间归月，不推断真实开始时间、不拆分跨月通话。
- 中间没有导入任何消息的月份须标注“无导入消息”，不能推断该月没有联系。

SQL 示例默认临时表为 `message(ts, type, content)`。ChatLab 版本可能采用其他表名或列名；先查看实际 schema，再替换，并限制在目标会话范围内。跨多个会话直接查询可能混入其他数据。

## 语音消息：`type=2`

正文最后一行为 `voiceDetails=` 加 JSON：

```json
{
  "durationMilliseconds": 1260,
  "durationSeconds": 1.26,
  "durationKnown": true,
  "durationSource": "voicemsg@voicelength",
  "sourceUnit": "milliseconds"
}
```

从 XML 的 `voicelength` 取值；`length` 通常涉及文件大小，不能替代时长。语音 XML 缺失、格式无效或没有合法非负整数值时，两个时长字段为 null，`durationKnown=false`。明确写入的 `voicelength="0"` 保留为已知 0 毫秒。

每月累计时优先对整数毫秒求和，避免逐条四舍五入带来的误差。不读取音频文件，不还原音频下载地址，不输出语音解密 key，也不会自动生成语音文字。

以上描述的是 ChatLab JSON 转换器。独立的[语音文件导出命令](voice-export.md)读取已解密媒体库，可保留原始 SILK、生成 MP3 和 `index.json`；不改变 ChatLab JSON 的字段或正文约定。语音索引同时保留 `recordedMilliseconds` 和可选的 `decodedMilliseconds`，前者是微信记录时长，后者是实际解码时长，两者不强制对齐。

## 消息映射和边界

微信文本映射为 ChatLab 0，图片 1，语音 2，视频 3，文件 4，表情 5，链接 7，位置 8，通话 23，引用 25。应用消息按高 32 位子类型和 XML 子类型识别；未知类型记为 99。

引用回复只取新的回复标题，避免把被引用的旧消息内容重复当成新发言。并非所有 XML 都已适配，未识别正文可能原样保留。输出属于分析用转换，不是包含全部媒体与内部字段的微信完整备份。
