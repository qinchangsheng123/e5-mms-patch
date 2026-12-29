#!/usr/bin/env python3
"""E5 系统升级页 prepare 只读目录误报修复（批次 B）。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-upgrade.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-upgrade.py --revert   # 用 /root/e5-backup/upgrade/e5-upgrade 恢复

改动 /usr/libexec/e5-upgrade：
  1. 选择工作目录前先真实探测可写（创建/删除 .e5-write-probe.$$），不再只靠
     [ -d /mnt/e5-data/e5linux ] + mkdir -p（对已存在目录在只读挂载上会误报成功）。
  2. /mnt/e5-data/e5linux/upgrade 不可写时回退到 /root/.e5-upgrade，并在 prepare
     输出 JSON 中带 fallback:true 与 note（回退原因）；回退目录也不可写则明确
     返回只读错误，不再误报可用。
  3. prepare 成功后把所选工作目录写入 /tmp/run/e5-upgrade/work，check/start/
     status/clean 继续沿用同一目录。

幂等：文件里已有 e5-patch-writable-workdir 标记时直接跳过；锚点异常不写文件。
"""
import os
import shutil
import sys

TARGET = "/usr/libexec/e5-upgrade"
BACKUP = "/root/e5-backup/upgrade/e5-upgrade"
MARK = "e5-patch-writable-workdir"
REVERT = "--revert" in sys.argv

OLD_HEAD = """umask 022
if [ -d /mnt/e5-data/e5linux ]; then WORK=/mnt/e5-data/e5linux/upgrade
else WORK=/root/.e5-upgrade; fi
ZIP=$WORK/package.zip
PKG=$WORK/pkg
mkdir -p "$STATE"
"""

NEW_HEAD = """umask 022
# e5-patch-writable-workdir: prepare probes real writability and falls back to /root/.e5-upgrade
mkdir -p "$STATE"
DEFAULT_WORK=/root/.e5-upgrade
if [ -d /mnt/e5-data/e5linux ]; then PREFERRED_WORK=/mnt/e5-data/e5linux/upgrade
else PREFERRED_WORK=$DEFAULT_WORK; fi
writable_dir() {
\t[ -d "$1" ] || mkdir -p "$1" 2>/dev/null || return 1
\t_probe="$1/.e5-write-probe.$$"
\t( : > "$_probe" ) 2>/dev/null || return 1
\trm -f "$_probe" 2>/dev/null
\treturn 0
}
WORK=$PREFERRED_WORK
[ -s "$STATE/work" ] && WORK=$(cat "$STATE/work" 2>/dev/null)
ZIP=$WORK/package.zip
PKG=$WORK/pkg
"""

OLD_PREP_MKDIR = '\tmkdir -p "$WORK" || fail "cannot make $WORK"\n'

OLD_PREP_RM = ('\trm -rf "$PKG" "$ZIP"; rm -f "$STATE/state" "$STATE/log" "$STATE/version"\n')
NEW_PREP_RM = (
    "\tWORK_NOTE=\n"
    "\tFALLBACK=0\n"
    "\tif ! writable_dir \"$PREFERRED_WORK\"; then\n"
    "\t\tWORK=$DEFAULT_WORK\n"
    "\t\tFALLBACK=1\n"
    "\t\tif [ \"$PREFERRED_WORK\" = /mnt/e5-data/e5linux/upgrade ]; then\n"
    "\t\t\tWORK_NOTE=\"userdata 目录不可写（只读挂载或权限不足），已回退到 $WORK\"\n"
    "\t\telse\n"
    "\t\t\tWORK_NOTE=\"默认工作目录 $PREFERRED_WORK 不可写，已回退到 $WORK\"\n"
    "\t\tfi\n"
    "\telse\n"
    "\t\tWORK=$PREFERRED_WORK\n"
    "\tfi\n"
    "\tif [ \"$FALLBACK\" = 1 ] && ! writable_dir \"$DEFAULT_WORK\"; then\n"
    "\t\tfail \"工作目录不可写（只读文件系统或权限不足）：$PREFERRED_WORK / $DEFAULT_WORK\"\n"
    "\tfi\n"
    "\tZIP=$WORK/package.zip\n"
    "\tPKG=$WORK/pkg\n"
    "\tprintf '%s\\n' \"$WORK\" > \"$STATE/work\"\n"
    "\trm -rf \"$PKG\" \"$ZIP\"; rm -f \"$STATE/state\" \"$STATE/log\" \"$STATE/version\"\n"
)

OLD_PREP_REPLY = ('\treply true "\\"path\\":\\"$ZIP\\",\\"free_mb\\":$((${free:-0} / 1024)),'
                  '\\"current\\":\\"$(jstr "$(cat /etc/e5/image-version 2>/dev/null)")\\",'
                  '\\"kernel\\":\\"$(uname -r)\\""\n')
NEW_PREP_REPLY = ('\treply true "\\"path\\":\\"$ZIP\\",\\"free_mb\\":$((${free:-0} / 1024)),'
                  '\\"fallback\\":$FALLBACK,\\"note\\":\\"$(jstr "$WORK_NOTE")\\",'
                  '\\"current\\":\\"$(jstr "$(cat /etc/e5/image-version 2>/dev/null)")\\",'
                  '\\"kernel\\":\\"$(uname -r)\\""\n')

OLD_CLEAN_RM = ('\trm -rf "$PKG" "$ZIP" "$WORK/boot-head.img"; rm -f "$STATE/state" "$STATE/version"\n')
NEW_CLEAN_RM = ('\trm -rf "$PKG" "$ZIP" "$WORK/boot-head.img"; rm -f "$STATE/state" "$STATE/version" "$STATE/work"\n')


def backup():
    if os.path.exists(BACKUP):
        return
    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    shutil.copy2(TARGET, BACKUP)


def patch():
    if not os.path.exists(TARGET):
        print("e5-upgrade: 不存在，跳过")
        return
    with open(TARGET, encoding="utf-8", newline="") as f:
        s = f.read()
    if MARK in s:
        print("e5-upgrade: 已打过，跳过")
        return
    anchors = [
        ("head", OLD_HEAD, 1),
        ("prepare_mkdir", OLD_PREP_MKDIR, 1),
        ("prepare_rm", OLD_PREP_RM, 1),
        ("prepare_reply", OLD_PREP_REPLY, 1),
        ("clean_rm", OLD_CLEAN_RM, 1),
    ]
    for name, anchor, expected in anchors:
        got = s.count(anchor)
        if got != expected:
            print("e5-upgrade: 锚点 %s 命中 %d 次（应为 %d），跳过" % (name, got, expected))
            return
    t = s.replace(OLD_HEAD, NEW_HEAD, 1)
    t = t.replace(OLD_PREP_MKDIR, "", 1)
    t = t.replace(OLD_PREP_RM, NEW_PREP_RM, 1)
    t = t.replace(OLD_PREP_REPLY, NEW_PREP_REPLY, 1)
    t = t.replace(OLD_CLEAN_RM, NEW_CLEAN_RM, 1)
    if MARK not in t or "writable_dir() {" not in t:
        print("e5-upgrade: 注入校验失败，跳过")
        return
    backup()
    tmp = TARGET + ".e5new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(t)
    os.chmod(tmp, 0o755)
    os.replace(tmp, TARGET)
    print("e5-upgrade: 已补（prepare 可写探测 + 只读回退）")


def revert():
    if os.path.exists(BACKUP):
        shutil.copy2(BACKUP, TARGET)
        os.chmod(TARGET, 0o755)
        print("恢复 %s" % TARGET)
    else:
        print("没有备份，跳过 %s" % TARGET)


if REVERT:
    revert()
else:
    try:
        patch()
    except Exception as e:
        print("patch-upgrade: 出错，跳过（%r）" % (e,))
