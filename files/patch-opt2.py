#!/usr/bin/env python3
"""信息屏 opt2 补丁（v1.0.14 候选）：熄屏降频，减少空醒与 mmcli/AT 轮询。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-opt2.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-opt2.py --revert   # 用 /root/e5-backup/opt2-orig 恢复

改动两处（幂等，锚点不唯一时跳过并说明原因，绝不写半成品）：

1. api.uc modem_status()：背光熄灭时缓存 TTL 300 s，亮屏仍为 MODEM_TTL（10 s），
   避免熄屏后页面/定时刷新每 10 s 敲 mmcli、GetCellInfo、AT+SPENGMD。
   同时修正原注释里过期的 "15s" 字样。
2. t551m-sim-status：亮屏 5 s 轮询；熄屏降到 60 s 一次，且熄屏等待期间
   探测背光的间隔由 2 s 放宽到 10 s（空醒减少 5 倍）。

兼容从原厂（73xx 字节纯 5 s 版）或已手工打过 opt2（7930 字节 2 s 版）升级。
"""
import os
import re
import shutil
import sys

SCREEN = "/usr/share/e5-infoscreen"
API = SCREEN + "/api.uc"
SIM = "/usr/libexec/t551m-sim-status"
BACKUP = "/root/e5-backup/opt2-orig"

REVERT = "--revert" in sys.argv

API_COMMENT = "// e5-opt2-dark-ttl: backlight off reuses last modem reading up to 300s (awake TTL MODEM_TTL)"
API_OLD_LINE = "\tlet cached = state_get('modem', MODEM_TTL);\n"
API_BLOCK = (
    "\t" + API_COMMENT + "\n"
    "\tlet _bls = glob('/sys/class/backlight/*/brightness');\n"
    "\tlet _awake = length(_bls) ? ((read_num(_bls[0]) ?? 0) > 0) : true;\n"
    "\tlet cached = state_get('modem', _awake ? MODEM_TTL : 300);\n"
)

SIM_MARK = "e5-opt2-sim-status"
SIM_COMMENT_OLD = "# e5-opt2-sim-status: 5s awake / 60s dark (DIM-QUIET), wakes quickly on backlight>0"
SIM_COMMENT = "# e5-opt2-sim-status: 5s awake / 60s dark (DIM-QUIET), backlight probed every 10s"
SIM_WAIT_OLD = "        stop.wait(max(.1, 5 - (time.monotonic() - started)))\n"
SIM_WAIT_NEW = (
    "        if _screen_on():\n"
    "            stop.wait(max(.1, 5 - (time.monotonic() - started)))\n"
    "        else:\n"
    "            deadline = started + 60\n"
    "            while not stop.is_set() and time.monotonic() < deadline:\n"
    "                if _screen_on():\n"
    "                    break\n"
    "                stop.wait(min(10.0, max(.1, deadline - time.monotonic())))\n"
)
SIM_SCREEN_FN = (
    "def _screen_on():\n"
    "    " + SIM_COMMENT + "\n"
    "    try:\n"
    "        for p in Path('/sys/class/backlight').glob('*/brightness'):\n"
    "            if int(p.read_text().strip()) > 0:\n"
    "                return True\n"
    "        return False\n"
    "    except (OSError, ValueError):\n"
    "        return True\n"
    "\n"
    "\n"
)


def backup(path):
    dst = os.path.join(BACKUP, path.lstrip("/"))
    if os.path.exists(dst):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(path, dst)


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def write(path, text):
    tmp = path + ".e5new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.replace(tmp, path)


def patch_api():
    if not os.path.exists(API):
        print("api.uc: 不存在，跳过")
        return
    s = read(API)
    changed = False
    if "e5-opt2-dark-ttl" in s:
        # 已纳管：只校正过期注释并核对结构
        if "_awake ? MODEM_TTL : 300" not in s:
            print("api.uc: 已有标记但缓存结构异常，跳过")
            return
        new, n = re.subn(r"(?m)^\t// e5-opt2-dark-ttl:[^\n]*$", "\t" + API_COMMENT, s, count=1)
        if n == 1 and new != s:
            backup(API)
            write(API, new)
            print("api.uc: 注释已校正")
        else:
            print("api.uc: 已打过，跳过")
        return
    if s.count(API_OLD_LINE) != 1:
        print("api.uc: 锚点命中 %d 次（应为 1），跳过" % s.count(API_OLD_LINE))
        return
    patched = s.replace(API_OLD_LINE, API_BLOCK, 1)
    if "e5-opt2-dark-ttl" not in patched or "_awake ? MODEM_TTL : 300" not in patched:
        print("api.uc: 注入校验失败，跳过")
        return
    backup(API)
    write(API, patched)
    print("api.uc: 已补（熄屏 TTL 300s）")


def patch_sim():
    if not os.path.exists(SIM):
        print("t551m-sim-status: 不存在，跳过")
        return
    s = read(SIM)
    if SIM_MARK in s:
        new = s
        if SIM_COMMENT_OLD in new:
            new = new.replace(SIM_COMMENT_OLD, SIM_COMMENT, 1)
        elif SIM_COMMENT not in new:
            new = re.sub(r"(?m)^    # e5-opt2-sim-status:[^\n]*$", "    " + SIM_COMMENT, new, count=1)
        if "min(2.0, max(.1, deadline - time.monotonic()))" in new:
            new = new.replace("min(2.0, max(.1, deadline - time.monotonic()))",
                              "min(10.0, max(.1, deadline - time.monotonic()))", 1)
        elif "min(10.0, max(.1, deadline - time.monotonic()))" not in new:
            print("t551m-sim-status: 已有标记但背光轮询结构异常，跳过")
            return
        if new != s:
            backup(SIM)
            write(SIM, new)
            os.chmod(SIM, 0o755)
            print("t551m-sim-status: 已更新（熄屏背光探测 2s -> 10s）")
        else:
            print("t551m-sim-status: 已打过，跳过")
        return
    if s.count(SIM_WAIT_OLD) != 1 or s.count("\ndef main():\n") != 1:
        print("t551m-sim-status: 锚点命中异常（等待行 %d / main %d），跳过" % (
            s.count(SIM_WAIT_OLD), s.count("\ndef main():\n")))
        return
    patched = s.replace("\ndef main():\n", "\n" + SIM_SCREEN_FN + "def main():\n", 1)
    patched = patched.replace(SIM_WAIT_OLD, SIM_WAIT_NEW, 1)
    if SIM_MARK not in patched or "min(10.0, max(.1, deadline - time.monotonic()))" not in patched:
        print("t551m-sim-status: 注入校验失败，跳过")
        return
    backup(SIM)
    write(SIM, patched)
    os.chmod(SIM, 0o755)
    print("t551m-sim-status: 已补（5s 亮屏 / 60s 熄屏，背光探测 10s）")


def revert():
    for path in (API, SIM):
        src = os.path.join(BACKUP, path.lstrip("/"))
        if os.path.exists(src):
            shutil.copy2(src, path)
            if path == SIM:
                os.chmod(SIM, 0o755)
            print("恢复 %s" % path)
        else:
            print("没有备份，跳过 %s" % path)


if REVERT:
    revert()
else:
    for fn in (patch_api, patch_sim):
        try:
            fn()
        except Exception as e:
            print("%s: 出错，跳过（%r）" % (fn.__name__, e))
