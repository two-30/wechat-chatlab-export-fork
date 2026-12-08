"""LLDB helper: retain only AES keys validated against configured WeChat DBs.

No candidate keys or message contents are printed. Unmatched keys stay in RAM.
Supports the arm64 WeChat process selected in LLDB, launched or attached.
"""
import hashlib
import hmac
import json
import os
import shlex
import struct
import time
from pathlib import Path

import lldb

ROOT = None
TARGETS = []
FOUND = {}
SEEN = set()
ERRORS = 0
REQUIRED = set()
HOOK_IDS = []
STARTED = 0
MAX_SECONDS = 180
MAX_CANDIDATES = 10000


def disable_hooks(target):
    for identifier in HOOK_IDS:
        target.FindBreakpointByID(identifier).SetEnabled(False)


def stop(debugger, command, result, internal_dict):
    target = debugger.GetSelectedTarget()
    for identifier in HOOK_IDS:
        target.BreakpointDelete(identifier)
    HOOK_IDS.clear()
    SEEN.clear()
    FOUND.clear()
    result.PutCString('Capture hooks removed. Detach the process before quitting LLDB.')


def key_matches_page(key, page):
    if len(key) != 32 or len(page) != 4096:
        return False
    salt = page[:16]
    mac_salt = bytes(value ^ 0x3A for value in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", key, mac_salt, 2, dklen=32)
    digest = hmac.new(mac_key, page[16:4032] + struct.pack("<I", 1), hashlib.sha512).digest()
    return hmac.compare_digest(digest, page[4032:4096])


def write_private_json(filename, data):
    path = ROOT / filename
    temporary = path.with_name(path.name + ".pending")
    fd = os.open(str(temporary), os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def save_status():
    write_private_json("verified-key-status.json", {
        "candidateCount": len(SEEN), "matchedCount": len(FOUND),
        "databaseCount": len(TARGETS), "requiredCount": len(REQUIRED),
        "requiredMatched": len(REQUIRED.intersection(FOUND)), "errors": ERRORS,
        "ready": bool(REQUIRED) and REQUIRED.issubset(FOUND),
    })


def capture(frame, key_register, length_register, algorithm_register):
    global ERRORS
    try:
        if time.monotonic() - STARTED > MAX_SECONDS or len(SEEN) >= MAX_CANDIDATES:
            disable_hooks(frame.GetThread().GetProcess().GetTarget())
            print('Capture limit reached. Pause LLDB, run verified_key_stop, then process detach.')
            return False
        if frame.FindRegister(length_register).GetValueAsUnsigned() != 32:
            return False
        if frame.FindRegister(algorithm_register).GetValueAsUnsigned() != 0:
            return False
        pointer = frame.FindRegister(key_register).GetValueAsUnsigned()
        error = lldb.SBError()
        key = frame.GetThread().GetProcess().ReadMemory(pointer, 32, error)
        fingerprint = hashlib.sha256(key).digest()
        if not error.Success() or len(key) != 32 or fingerprint in SEEN:
            return False
        SEEN.add(fingerprint)
        matched = False
        for relative, page in TARGETS:
            if relative not in FOUND and key_matches_page(key, page):
                FOUND[relative] = {"enc_key": key.hex()}
                matched = True
        if matched:
            write_private_json("all_keys_compat.json", FOUND)
            print("Verified database keys: %d/%d; required %d/%d" % (
                len(FOUND), len(TARGETS), len(REQUIRED.intersection(FOUND)), len(REQUIRED)))
            if REQUIRED.issubset(FOUND):
                target = frame.GetThread().GetProcess().GetTarget()
                disable_hooks(target)
        save_status()
    except Exception:
        ERRORS += 1
        save_status()
    return False


def capture_cccrypt(frame, location, *unused):
    return capture(frame, "x3", "x4", "x1")


def capture_mode(frame, location, *unused):
    return capture(frame, "x5", "x6", "x2")


def arm(debugger, command, result, internal_dict):
    global ROOT, TARGETS, REQUIRED, FOUND, SEEN, ERRORS, HOOK_IDS, STARTED
    target = debugger.GetSelectedTarget()
    if not target.GetTriple().startswith("arm64"):
        result.SetError("This helper requires the arm64 WeChat process.")
        return
    arguments = shlex.split(command)
    include_media = bool(arguments and arguments[0] == '--include-media')
    if include_media:
        arguments = arguments[1:]
    if len(arguments) != 1:
        result.SetError('Usage: verified_key_capture [--include-media] "/absolute/path/to/private"')
        return
    ROOT = Path(arguments[0]).expanduser().resolve()
    for identifier in HOOK_IDS:
        target.BreakpointDelete(identifier)
    HOOK_IDS = []
    config = json.loads((ROOT / "config.json").read_text())
    database_root = Path(config["db_dir"])
    TARGETS = []
    for path in sorted(database_root.rglob("*.db")):
        with path.open("rb") as stream:
            page = stream.read(4096)
        if len(page) == 4096 and not page.startswith(b"SQLite format 3"):
            TARGETS.append((path.relative_to(database_root).as_posix(), page))
    REQUIRED = {"contact/contact.db"} | {
        path.relative_to(database_root).as_posix()
        for path in (database_root / "message").glob("message_[0-9]*.db")
    }
    if include_media:
        media = {path.relative_to(database_root).as_posix()
                 for path in (database_root / "message").glob("media_[0-9]*.db")}
        if not media:
            result.SetError("No media databases found; no hooks installed.")
            return
        REQUIRED.update(media)
    if not REQUIRED.issubset({relative for relative, _ in TARGETS}):
        result.SetError("Required database headers were not found; no hooks installed.")
        return
    FOUND = {}
    SEEN = set()
    ERRORS = 0
    for filename in ('all_keys.json', 'all_keys_compat.json'):
        path = ROOT / filename
        if path.exists():
            existing = json.loads(path.read_text())
            for relative, page in TARGETS:
                info = existing.get(relative)
                if isinstance(info, dict) and info.get('enc_key'):
                    key = bytes.fromhex(info['enc_key'])
                    if key_matches_page(key, page):
                        FOUND[relative] = {'enc_key': key.hex()}
                        SEEN.add(hashlib.sha256(key).digest())
    if REQUIRED.issubset(FOUND):
        save_status()
        result.PutCString('Required keys are already verified; no hooks installed.')
        return
    HOOK_IDS = []
    STARTED = time.monotonic()
    module = __name__
    for symbol, callback in [
        ("CCCrypt", "capture_cccrypt"),
        ("CCCryptorCreate", "capture_cccrypt"),
        ("CCCryptorCreateWithMode", "capture_mode"),
    ]:
        breakpoint = target.BreakpointCreateByName(symbol)
        # Filter registers in the Python callback above. LLDB expression
        # conditions caused a JIT evaluation loop on this installed debugger.
        breakpoint.SetScriptCallbackFunction(module + "." + callback)
        HOOK_IDS.append(breakpoint.GetID())
        result.PutCString("Hook %s: %d locations" % (symbol, breakpoint.GetNumLocations()))
    write_private_json("all_keys_compat.json", FOUND)
    save_status()
    result.PutCString("Ready. Only HMAC-verified database keys will be saved; no keys printed.")


def __lldb_init_module(debugger, internal_dict):
    debugger.HandleCommand("command script add -f " + __name__ + ".arm verified_key_capture")
    debugger.HandleCommand("command script add -f " + __name__ + ".stop verified_key_stop")
