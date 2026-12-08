#!/usr/bin/env python3
"""Offline SQLCipher recovery from DB+WAL copies; never change live databases."""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import uuid


def save(path, value):
    temporary = path.with_name(path.name + ".pending")
    descriptor = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    os.fchmod(descriptor, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    os.replace(temporary, path)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def ensure_quit():
    result = subprocess.run(["pgrep", "-x", "WeChat"], stdout=subprocess.DEVNULL)
    if result.returncode == 0:
        raise RuntimeError("微信仍在运行。请先正常退出微信，再创建快照。")
    if result.returncode != 1:
        raise RuntimeError("无法检查微信进程，未创建快照。")


def selected_paths(source, include_media=False):
    paths = [source / "contact/contact.db"]
    paths.extend(sorted((source / "message").glob("message_[0-9]*.db")))
    if not paths[0].is_file() or len(paths) == 1:
        raise RuntimeError("缺少联系人库或消息库，无法建立完整的导出快照。")
    if include_media:
        media = sorted((source / "message").glob("media_[0-9]*.db"))
        if not media:
            raise RuntimeError("未找到 message/media_*.db，无法创建语音媒体快照。")
        paths.extend(media)
    return paths


def snapshot(root, include_media=False):
    ensure_quit()
    config = json.loads((root / "config.json").read_text())
    source = Path(config["db_dir"]).expanduser().resolve()
    paths = selected_paths(source, include_media)
    keys = json.loads((root / config["keys_file"]).read_text())
    relatives = [path.relative_to(source).as_posix() for path in paths]
    missing = [relative for relative in relatives if relative not in keys]
    if missing:
        raise RuntimeError("必要数据库密钥不齐，先重新捕获。缺少：" + ", ".join(missing))
    identifier = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    destination = root / "snapshots" / identifier
    destination.mkdir(parents=True, mode=0o700)
    entries, observed = [], []
    for path in paths:
        relative = path.relative_to(source).as_posix()
        entry = {"path": relative, "files": []}
        for suffix in ("", "-wal"):
            origin = Path(str(path) + suffix)
            if not origin.exists():
                observed.append((origin, None))
                continue
            before = origin.stat()
            target = destination / (relative + suffix)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(origin, target)
            os.chmod(target, 0o600)
            after = origin.stat()
            signature = (before.st_size, before.st_mtime_ns, before.st_ino)
            if signature != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise RuntimeError("复制时源文件发生变化；当前快照无效，请保持微信退出后重试。")
            observed.append((origin, signature))
            entry["files"].append({"suffix": suffix, "bytes": before.st_size, "sha256": sha256(target)})
        entries.append(entry)
    ensure_quit()
    for origin, signature in observed:
        if signature is None:
            if origin.exists():
                raise RuntimeError("复制期间出现了新的 WAL，快照无效。")
        else:
            current = origin.stat()
            if signature != (current.st_size, current.st_mtime_ns, current.st_ino):
                raise RuntimeError("复制期间源文件发生变化，快照无效。")
    save(destination / "manifest.json", {"snapshotId": identifier, "databases": entries})
    save(root / "snapshot-status.json", {"directory": str(destination), "snapshotId": identifier})
    print(f"已保存 {len(entries)} 个数据库及存在的 WAL：{destination}")
    print("快照完成，现在可以重新打开微信；后续仅操作副本。")


def safe_relative(value):
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise RuntimeError("清单包含不安全的相对路径。")
    return path


def run_sqlcipher(binary, path, key, partial):
    if not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        raise RuntimeError("密钥格式不符合 32 字节 AES 原始密钥。")
    with path.open("rb") as stream:
        salt = stream.read(16).hex()
    quoted = str(partial).replace("'", "''")
    script = ('.bail on\nPRAGMA key = "x\'' + key + salt + '\'";\n'
              'PRAGMA cipher_compatibility = 4;\nSELECT count(*) FROM sqlite_master;\n'
              '.print CHECKPOINT_BEGIN\nPRAGMA wal_checkpoint(TRUNCATE);\n.print CHECKPOINT_END\n'
              '.print CIPHER_CHECK_BEGIN\nPRAGMA cipher_integrity_check;\n.print CIPHER_CHECK_END\n'
              "ATTACH DATABASE '" + quoted + "' AS plaintext KEY '';\n"
              "SELECT sqlcipher_export('plaintext');\nDETACH DATABASE plaintext;\n")
    # Key material travels through stdin, never process argv or public output.
    return subprocess.run([binary, str(path)], input=script, text=True,
                          capture_output=True, timeout=900)


def decrypt(root, binary, output):
    binary = shutil.which(binary)
    if not binary:
        raise RuntimeError("未找到 sqlcipher；安装后重试，或使用 --sqlcipher 指定可执行文件。")
    config = json.loads((root / "config.json").read_text())
    keys = json.loads((root / config["keys_file"]).read_text())
    state = json.loads((root / "snapshot-status.json").read_text())
    snapshot_root = Path(state["directory"])
    manifest = json.loads((snapshot_root / "manifest.json").read_text())
    entries = manifest["databases"]
    if manifest["snapshotId"] != state["snapshotId"] or not entries:
        raise RuntimeError("快照清单与状态不一致或为空。")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Each run gets fresh copies, so old -wal/-shm files cannot contaminate recovery.
    working = root / "recovery-work" / uuid.uuid4().hex
    working.mkdir(parents=True, mode=0o700)
    for entry in entries:
        relative = safe_relative(entry["path"])
        if (output / relative).exists():
            raise RuntimeError("目标明文库已存在，未覆盖；请用 --output 指定新目录。")
        if entry["path"] not in keys:
            raise RuntimeError("必要数据库密钥不齐，请重新捕获密钥。")
    results = []
    for entry in entries:
        relative = safe_relative(entry["path"])
        copy = working / relative
        copy.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        for item in entry["files"]:
            if item["suffix"] not in ("", "-wal"):
                raise RuntimeError("快照清单包含不支持的文件后缀。")
            origin = Path(str(snapshot_root / relative) + item["suffix"])
            if sha256(origin) != item["sha256"]:
                raise RuntimeError("快照文件校验失败；未继续解密。")
            shutil.copyfile(origin, Path(str(copy) + item["suffix"]))
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        partial = working / (str(relative) + ".plaintext.partial")
        print("正在恢复：", relative, flush=True)
        key = keys[entry["path"]]["enc_key"]
        run = run_sqlcipher(binary, copy, key, partial)
        # SQLCipher error messages may echo input. Redact keys before writing logs.
        log = (run.stdout + "\n" + run.stderr).replace(key, "[REDACTED]").replace(key.upper(), "[REDACTED]")
        (working / (str(relative) + ".log")).write_text(log)
        cipher_check = run.stdout.partition("CIPHER_CHECK_BEGIN\n")[2].partition("CIPHER_CHECK_END")[0].strip()
        checkpoint = run.stdout.partition("CHECKPOINT_BEGIN\n")[2].partition("CHECKPOINT_END")[0].strip()
        status = "ok"
        if run.returncode:
            status = "sqlcipher_failed"
        elif "CHECKPOINT_END" not in run.stdout or not checkpoint.startswith("0|"):
            status = "wal_checkpoint_failed"
        elif "CIPHER_CHECK_END" not in run.stdout or cipher_check:
            status = "cipher_integrity_failed"
        else:
            with sqlite3.connect(partial.resolve().as_uri() + "?mode=ro", uri=True) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    status = "sqlite_integrity_failed"
        if status == "ok":
            # Hard link with exclusive destination: no silent overwrites, even in a race.
            os.link(partial, target)
        results.append({"path": entry["path"], "status": status})
        save(working / "decryption-status.json", {"snapshotId": state["snapshotId"], "databases": results})
        if status != "ok":
            raise RuntimeError(f"{relative} 校验未通过（{status}），请检查私有工作目录中的日志。")
    print(f"全部 {len(results)} 个库已恢复并通过校验：{output}")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="创建退出状态下的 DB+WAL 快照，再在副本中解密与校验。")
    parser.add_argument("action", choices=("snapshot", "decrypt"))
    parser.add_argument("--project-dir", required=True, type=Path)
    parser.add_argument("--sqlcipher", default="sqlcipher")
    parser.add_argument("--output", type=Path, help="明文数据库输出目录，默认私有目录下 decrypted")
    parser.add_argument("--include-media", action="store_true", help="创建快照时同时纳入语音媒体分库及 WAL")
    args = parser.parse_args()
    if args.include_media and args.action != "snapshot":
        parser.error("--include-media 仅用于 snapshot；decrypt 自动恢复清单中的全部库。")
    root = args.project_dir.expanduser().resolve()
    try:
        if args.action == "snapshot":
            snapshot(root, args.include_media)
        else:
            output = (args.output or root / "decrypted").expanduser().resolve()
            decrypt(root, args.sqlcipher, output)
    except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        print("错误：" + str(error), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
