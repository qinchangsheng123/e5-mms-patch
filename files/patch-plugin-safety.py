#!/usr/bin/env python3
"""信息屏插件安装器安全补丁（/usr/libexec/e5-infoscreen/plugin）。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-plugin-safety.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-plugin-safety.py --revert   # 用 /root/e5-backup/webopt-w1-20261229/ 恢复

改动（幂等锚点替换，失败不写半成品）：
  1. 升级/覆写/移除前自动备份原插件目录与 www 链接到
     /root/e5-backup/webopt-w1-20261229/plugin-backup/；
     安装/链接/移除任一步失败自动回滚并返回非零；
  2. 归档安全复检：BusyBox tar 会静默剥掉成员名开头的 ../ 或 /，因此 tar
     在解包前用 Python tarfile 读取原始成员名做绝对路径/..、条目类型
     （仅普通文件/目录，拒绝软链/硬链/设备）与解包大小上限预检；解包后再次
     校验仅允许普通文件与目录；可选 `<package>.sha256` 或 EXPECT_SHA256 校验；
  3. 商店兼容：do_get 继续按索引 SHA-256 + EXPECT_ID 校验并安装，
     远端商店格式与 4 个已装插件不受影响。
"""
import os
import shutil
import sys

TARGET = "/usr/libexec/e5-infoscreen/plugin"
BACKUP = "/root/e5-backup/webopt-w1-20261229"
MARK = "e5-plugin-safety-v1"
REVERT = "--revert" in sys.argv

HELPERS_OLD = 'manifest_get() { jsonfilter -i "$1/manifest.json" -e "$2" 2>/dev/null; }\n'
HELPERS_NEW = HELPERS_OLD + r'''
# e5-plugin-safety-v1: pre-upgrade backup + failure rollback + archive/hash checks
SAFE_BACKUP=/root/e5-backup/webopt-w1-20261229/plugin-backup
backup_plugin() {
	local id=$1
	mkdir -p "$SAFE_BACKUP" || die "cannot create plugin backup directory"
	rm -rf "$SAFE_BACKUP/$id.user.tmp" "$SAFE_BACKUP/$id.www.tmp" "$SAFE_BACKUP/$id.www.link.tmp"
	if [ -d "$USER_DIR/$id" ]; then
		cp -a "$USER_DIR/$id" "$SAFE_BACKUP/$id.user.tmp" || die "cannot backup plugin $id"
		rm -rf "$SAFE_BACKUP/$id.user"
		mv "$SAFE_BACKUP/$id.user.tmp" "$SAFE_BACKUP/$id.user"
	else
		rm -rf "$SAFE_BACKUP/$id.user"
	fi
	if [ -L "$WWW/$id" ]; then
		rm -rf "$SAFE_BACKUP/$id.www"
		readlink "$WWW/$id" > "$SAFE_BACKUP/$id.www.link.tmp" || die "cannot backup plugin link $id"
		rm -f "$SAFE_BACKUP/$id.www.link"
		mv "$SAFE_BACKUP/$id.www.link.tmp" "$SAFE_BACKUP/$id.www.link"
	elif [ -d "$WWW/$id" ]; then
		cp -a "$WWW/$id" "$SAFE_BACKUP/$id.www.tmp" || die "cannot backup built-in plugin $id"
		rm -rf "$SAFE_BACKUP/$id.www" "$SAFE_BACKUP/$id.www.link"
		mv "$SAFE_BACKUP/$id.www.tmp" "$SAFE_BACKUP/$id.www"
	else
		rm -f "$SAFE_BACKUP/$id.www.link" 2>/dev/null || true
		rm -rf "$SAFE_BACKUP/$id.www"
	fi
}
rollback_plugin() {
	local id=$1 was_removed=$2
	rm -rf "$USER_DIR/$id.new" 2>/dev/null || true
	rm -rf "$USER_DIR/$id" 2>/dev/null || true
	if [ -d "$SAFE_BACKUP/$id.user" ]; then
		if ! cp -a "$SAFE_BACKUP/$id.user" "$USER_DIR/$id"; then
			echo "rollback: cannot restore plugin $id" >&2
		fi
	fi
	if [ -L "$WWW/$id" ]; then rm -f "$WWW/$id" 2>/dev/null || true; fi
	if [ -d "$WWW/$id" ] && [ ! -L "$WWW/$id" ]; then rm -rf "$WWW/$id" 2>/dev/null || true; fi
	if [ -f "$SAFE_BACKUP/$id.www.link" ]; then
		mkdir -p "$WWW" || true
		ln -s "$(cat "$SAFE_BACKUP/$id.www.link")" "$WWW/$id" 2>/dev/null || true
	elif [ -d "$SAFE_BACKUP/$id.www" ]; then
		cp -a "$SAFE_BACKUP/$id.www" "$WWW/$id" 2>/dev/null || true
	elif [ -d "$USER_DIR/$id" ]; then
		mkdir -p "$WWW" || true
		ln -s "$USER_DIR/$id" "$WWW/$id" 2>/dev/null || true
	fi
	if [ "$was_removed" = 1 ]; then mark_removed "$id"; else unmark_removed "$id"; fi
	if [ -d "$USER_DIR/$id" ] && [ "$was_removed" != 1 ] && [ ! -e "$WWW/$id" ] && [ ! -L "$WWW/$id" ]; then
		do_link >/dev/null 2>&1 || true
	fi
}

tar_safety_check() {
	python3 - "$1" "$MAX_KB" <<'PY'
import sys
import tarfile

path = sys.argv[1]
max_kb = int(sys.argv[2])
total = 0
try:
    with tarfile.open(path, 'r:*') as tf:
        for m in tf:
            name = m.name
            if name.startswith('/') or '..' in name.split('/'):
                print('the archive has absolute paths or ..: %s' % name, file=sys.stderr)
                sys.exit(1)
            if not (m.isfile() or m.isdir()):
                print('the archive has links or special files: %s' % name, file=sys.stderr)
                sys.exit(1)
            if m.isfile():
                total += m.size
                if total > max_kb * 1024:
                    print('more than 20 MB unpacked', file=sys.stderr)
                    sys.exit(1)
except SystemExit:
    raise
except Exception as e:
    print('cannot inspect archive: %s' % e, file=sys.stderr)
    sys.exit(1)
PY
}
'''

DO_LINK_OLD = 'do_link() {\n\tmkdir -p "$USER_DIR" "$WWW"\n'
DO_LINK_NEW = 'do_link() {\n\tlocal id\n\tmkdir -p "$USER_DIR" "$WWW"\n'

SHA_OLD = (
    '\t[ -f "$f" ] || die "no such file: $f"\n'
    '\tT=$(mktemp -d /tmp/e5-plugin.XXXXXX) || die "no temporary directory"\n'
)
SHA_NEW = (
    '\t[ -f "$f" ] || die "no such file: $f"\n'
    '\t# e5-plugin-safety-v1: optional .sha256 sidecar or EXPECT_SHA256 verification\n'
    '\tactual_sha=$(sha256sum "$f" | awk \'{print $1}\')\n'
    '\tif [ -n "${EXPECT_SHA256:-}" ] && [ "$actual_sha" != "$EXPECT_SHA256" ]; then die "SHA-256 mismatch"; fi\n'
    '\tif [ -f "$f.sha256" ]; then\n'
    '\t\twant_sha=$(awk \'NF {print $1; exit}\' "$f.sha256" | tr \'A-F\' \'a-f\')\n'
    '\t\techo "$want_sha" | grep -qE \'^[0-9a-f]{64}$\' || die "invalid .sha256 file"\n'
    '\t\t[ "$want_sha" = "$actual_sha" ] || die "SHA-256 mismatch ($f.sha256)"\n'
    '\tfi\n'
    '\tT=$(mktemp -d /tmp/e5-plugin.XXXXXX) || die "no temporary directory"\n'
)

TAR_OLD = (
    '\techo "$list" | grep -qE \'(^/|(^|/)\\.\\.(/|$))\' && die "the archive has absolute paths or .."\n'
    '\tmkdir "$T/x"\n'
    '\tcase $kind in\n'
    '\t\tzip) unzip_ -q "$f" -d "$T/x" >/dev/null 2>&1 || die "cannot unpack" ;;\n'
    '\t\ttgz) tar -xzf "$f" -C "$T/x" 2>/dev/null || die "cannot unpack" ;;\n'
    '\tesac\n'
    '\t[ -z "$(find "$T/x" -type l)" ] || die "the archive has links"\n'
    '\t[ "$(du -sk "$T/x" | cut -f1)" -le $MAX_KB ] || die "more than 20 MB unpacked"\n'
)
TAR_NEW = (
    '\tif [ "$kind" = tgz ]; then\n'
    '\t\t# e5-plugin-safety-v1: raw names/types/size before BusyBox tar strips ../ or /\n'
    '\t\ttar_safety_check "$f" || die "unsafe tar archive"\n'
    '\telse\n'
    '\t\techo "$list" | grep -qE \'(^/|(^|/)\\.\\.(/|$))\' && die "the archive has absolute paths or .."\n'
    '\tfi\n'
    '\tmkdir "$T/x"\n'
    '\tcase $kind in\n'
    '\t\tzip) unzip_ -q "$f" -d "$T/x" >/dev/null 2>&1 || die "cannot unpack" ;;\n'
    '\t\ttgz) tar -xzf "$f" -C "$T/x" 2>/dev/null || die "cannot unpack" ;;\n'
    '\tesac\n'
    '\t[ -z "$(find "$T/x" ! -type f ! -type d)" ] || die "the archive has links or special files"\n'
    '\t[ "$(du -sk "$T/x" | cut -f1)" -le $MAX_KB ] || die "more than 20 MB unpacked"\n'
)

INSTALL_OLD = (
    '\tmkdir -p "$USER_DIR"\n'
    '\trm -rf "$USER_DIR/$id.new"\n'
    '\tcp -a "$src" "$USER_DIR/$id.new" || die "cannot copy"\n'
    '\tchmod -R u=rwX,go=rX "$USER_DIR/$id.new"\n'
    '\trm -rf "$USER_DIR/$id"\n'
    '\tmv "$USER_DIR/$id.new" "$USER_DIR/$id"\n'
    '\tdo_link\n'
    '\tunmark_removed "$id"\n'
    '\techo "installed $id $(manifest_get "$USER_DIR/$id" \'@.version\')"\n'
)
INSTALL_NEW = (
    '\tmkdir -p "$USER_DIR"\n'
    '\twas_removed=0; removed "$id" && was_removed=1\n'
    '\t# e5-plugin-safety-v1: backup before overwriting and rollback on any later failure\n'
    '\tbackup_plugin "$id"\n'
    '\trm -rf "$USER_DIR/$id.new"\n'
    '\tcp -a "$src" "$USER_DIR/$id.new" || { rollback_plugin "$id" "$was_removed"; die "cannot copy"; }\n'
    '\tchmod -R u=rwX,go=rX "$USER_DIR/$id.new" || { rollback_plugin "$id" "$was_removed"; die "cannot chmod"; }\n'
    '\trm -rf "$USER_DIR/$id" || { rollback_plugin "$id" "$was_removed"; die "cannot replace"; }\n'
    '\tmv "$USER_DIR/$id.new" "$USER_DIR/$id" || { rollback_plugin "$id" "$was_removed"; die "cannot install"; }\n'
    '\tif ! do_link; then rollback_plugin "$id" "$was_removed"; die "cannot link"; fi\n'
    '\tif ! unmark_removed "$id"; then rollback_plugin "$id" "$was_removed"; die "cannot finish"; fi\n'
    '\techo "installed $id $(manifest_get "$USER_DIR/$id" \'@.version\')"\n'
)

REMOVE_OLD = (
    '\tif [ -d "$USER_DIR/$id" ]; then\n'
    '\t\trm -rf "$USER_DIR/$id"\n'
    '\t\trm -f "$WWW/$id"\n'
    '\telif [ -d "$WWW/$id" ]; then\n'
    '\t\t# a built-in one: gone until the next image update puts it back\n'
    '\t\trm -rf "$WWW/$id"\n'
    '\telse\n'
    '\t\tdie "no app $id"\n'
    '\tfi\n'
    '\tmark_removed "$id"\n'
    '\techo "removed $id"\n'
)
REMOVE_NEW = (
    '\tif [ -d "$USER_DIR/$id" ]; then\n'
    '\t\twas_removed=0; removed "$id" && was_removed=1\n'
    '\t\tbackup_plugin "$id"\n'
    '\t\trm -rf "$USER_DIR/$id" || { rollback_plugin "$id" "$was_removed"; die "cannot remove"; }\n'
    '\t\trm -f "$WWW/$id" || { rollback_plugin "$id" "$was_removed"; die "cannot unlink"; }\n'
    '\telif [ -d "$WWW/$id" ]; then\n'
    '\t\t# a built-in one: gone until the next image update puts it back\n'
    '\t\twas_removed=0; removed "$id" && was_removed=1\n'
    '\t\tbackup_plugin "$id"\n'
    '\t\trm -rf "$WWW/$id" || { rollback_plugin "$id" "$was_removed"; die "cannot remove"; }\n'
    '\telse\n'
    '\t\tdie "no app $id"\n'
    '\tfi\n'
    '\tif ! mark_removed "$id"; then rollback_plugin "$id" "$was_removed"; die "cannot mark removed"; fi\n'
    '\techo "removed $id"\n'
)

GET_OLD = '\t( EXPECT_ID=$id do_install "$f" ); rc=$?\n'
GET_NEW = '\t( EXPECT_ID=$id EXPECT_SHA256=$sum do_install "$f" ); rc=$?\n'

PAIRS = [
    ("helpers", HELPERS_OLD, HELPERS_NEW),
    ("do_link.local_id", DO_LINK_OLD, DO_LINK_NEW),
    ("install.sha256", SHA_OLD, SHA_NEW),
    ("tar.safety", TAR_OLD, TAR_NEW),
    ("install.backup.rollback", INSTALL_OLD, INSTALL_NEW),
    ("remove.backup.rollback", REMOVE_OLD, REMOVE_NEW),
    ("store.sha256", GET_OLD, GET_NEW),
]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    tmp = path + ".safety-new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    try:
        shutil.copystat(path, tmp)
    except Exception:
        pass
    os.replace(tmp, path)


def backup(path):
    dst = os.path.join(BACKUP, path.lstrip("/"))
    if os.path.exists(dst):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(path, dst)


def patch():
    s = read(TARGET)
    if MARK in s:
        missing = [name for name, _old, new in PAIRS if new not in s]
        if missing:
            raise ValueError("标记存在但内容不完整: %s" % ", ".join(missing))
        print("%s: 已打过 e5-plugin-safety-v1，跳过" % TARGET)
        return
    t = s
    for name, old, new in PAIRS:
        n = t.count(old)
        if n != 1:
            raise ValueError("%s 锚点命中 %d 次（应为 1）" % (name, n))
        t = t.replace(old, new, 1)
    if MARK not in t:
        raise ValueError("注入校验失败")
    for name, _old, new in PAIRS:
        if new not in t:
            raise ValueError("%s 新片段校验失败" % name)
    backup(TARGET)
    write(TARGET, t)
    print("%s: 已补（e5-plugin-safety-v1：备份/回滚 + tar/sha256 校验）" % TARGET)


def revert():
    src = os.path.join(BACKUP, TARGET.lstrip("/"))
    if not os.path.exists(src):
        print("没有备份，跳过 %s" % TARGET)
        return
    shutil.copy2(src, TARGET)
    print("恢复 %s" % TARGET)


if REVERT:
    revert()
else:
    try:
        patch()
    except Exception as e:
        print("patch-plugin-safety: 出错，未写入（%s）" % (e,))
        sys.exit(1)
