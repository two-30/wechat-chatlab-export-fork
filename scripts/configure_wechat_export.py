#!/usr/bin/env python3
"""Create private configuration without placing account data in the repository."""
import argparse
import json
import os
from pathlib import Path
import tempfile


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="选择本机微信数据库，并写入独立的私有工作目录。")
    parser.add_argument("project_dir", type=Path, help="私有工作目录，可不存在")
    parser.add_argument("--db-dir", type=Path, help="自定义存储位置时，指定 db_storage")
    args = parser.parse_args()
    if args.db_dir:
        chosen = args.db_dir.expanduser().resolve()
    else:
        root = Path.home() / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"
        candidates = sorted(path for path in root.glob("*/db_storage") if path.is_dir())
        if not candidates:
            parser.error("未找到默认 db_storage；先登录微信，或使用 --db-dir 指定路径。")
        if len(candidates) == 1:
            chosen = candidates[0]
        else:
            for index, path in enumerate(candidates, 1):
                print(f"{index}. {path}")
            try:
                index = int(input("选择要导出的本机账号序号："))
                if not 1 <= index <= len(candidates):
                    raise ValueError
            except (ValueError, EOFError):
                parser.error("账号序号无效，未写入配置。")
            chosen = candidates[index - 1]
    if not (chosen / "contact/contact.db").is_file():
        parser.error("该目录缺少 contact/contact.db；请检查微信版本、账号及路径。")
    project = args.project_dir.expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = project / "config.json"
    if path.exists():
        parser.error("config.json 已存在；请检查现有配置，或选择新的工作目录。")
    config = {"db_dir": str(chosen), "keys_file": "all_keys_compat.json"}
    descriptor, temporary = tempfile.mkstemp(prefix="config-", suffix=".pending", dir=project)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(config, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    os.replace(temporary, path)
    print(f"配置已写入：{path}")
    print("配置包含个人数据库路径，请勿公开。")


if __name__ == "__main__":
    main()
