#!/usr/bin/env python3
"""插件同步单一真源补丁（LuCI view 软链 + 幂等跳过无谓写入/缓存清理/rpcd reload/sampler 重启）。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-plugins-sync.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-plugins-sync.py --revert   # 用 /root/e5-backup/webopt-w1-20261229/ 恢复

内容：
  1. 将 4 个可软链的 LuCI view 文件改为指向插件源件的单一真源软链：
     - /www/luci-static/resources/view/powermon/index.js -> /usr/share/e5-infoscreen/www/plugins/powermon/luci/index.js
     - /www/luci-static/resources/view/e5-navbar/navigation.js -> /usr/share/e5-infoscreen/www/plugins/navbar/luci/navigation.js
     - /www/luci-static/resources/view/e5-webapps/apps.js -> /etc/e5-infoscreen/plugins/webapps/luci/apps.js
     - /www/luci-static/resources/view/e5-webapps/screen.js -> /etc/e5-infoscreen/plugins/webapps/luci/screen.js
  2. 给 powermon/navbar/webapps 的 ensure_installed/luci_ensure 加 e5-plugins-sync-v1：
     - 源与目标已一致时直接 continue，不写文件、不清 /tmp/luci-*、不 reload rpcd、不重启采样器；
     - 仅 view JS 变化时也不 reload rpcd / 清菜单缓存（静态 JS 直接生效）；
     - 保留原有菜单/ACL/服务安装逻辑与 4 个已装插件兼容。
  3. 保留 --revert，从 /root/e5-backup/webopt-w1-20261229/ 恢复原件与常规文件
     （原 view 文件会先删除软链再复制回备份原件）。
"""
import os
import shutil
import sys

BACKUP = "/root/e5-backup/webopt-w1-20261229"
MARK = "e5-plugins-sync-v1"
REVERT = "--revert" in sys.argv

VIEW_LINKS = [
    ("/www/luci-static/resources/view/powermon/index.js",
     "/usr/share/e5-infoscreen/www/plugins/powermon/luci/index.js"),
    ("/www/luci-static/resources/view/e5-navbar/navigation.js",
     "/usr/share/e5-infoscreen/www/plugins/navbar/luci/navigation.js"),
    ("/www/luci-static/resources/view/e5-webapps/apps.js",
     "/etc/e5-infoscreen/plugins/webapps/luci/apps.js"),
    ("/www/luci-static/resources/view/e5-webapps/screen.js",
     "/etc/e5-infoscreen/plugins/webapps/luci/screen.js"),
]

POWERMON_BACKEND = "/usr/share/e5-infoscreen/www/plugins/powermon/backend.uc"
NAVBAR_BACKEND = "/usr/share/e5-infoscreen/www/plugins/navbar/backend.uc"
WEBAPPS_BACKEND = "/etc/e5-infoscreen/plugins/webapps/backend.uc"

POWERMON_PAIRS = [
    (
        "\t\tlet changed_init = false, changed_luci = false;\n",
        "\t\t// e5-plugins-sync-v1: single-source view symlink; identical files skip writes/cache/reload/restart\n"
        "\t\tlet changed_init = false, changed_luci = false, changed_view = false;\n",
    ),
    (
        "\t\t\tif (readfile(f[1]) == want) continue;\n",
        "\t\t\tif (readfile(f[1]) == want) continue;  // in sync: no write/cache/reload/restart\n",
    ),
    (
        "\t\t\tif (f[2]) changed_init = true; else changed_luci = true;\n",
        "\t\t\tif (f[2]) changed_init = true;\n"
        "\t\t\telse if (match(f[0], /\\.js$/)) changed_view = true;\n"
        "\t\t\telse changed_luci = true;\n",
    ),
    (
        "\t\tif (changed_luci) {\n",
        "\t\tif (changed_view)\n"
        "\t\t\tctx.log('LuCI page updated: 状态 -> 功率监测');\n"
        "\t\tif (changed_luci) {\n",
    ),
    (
        "\t\t// (a reinstalled app: service.sh changed under the running one)\n",
        "\t\t// e5-plugins-sync-v1: restart only when the running copy really differs\n"
        "\t\t// (a reinstalled app: service.sh changed under the running one)\n",
    ),
]

NAVBAR_PAIRS = [
    (
        "\tfunction luci_ensure() {\n\t\tlet changed = false;\n",
        "\tfunction luci_ensure() {\n"
        "\t\t// e5-plugins-sync-v1: single-source view symlink; identical targets skip writes/cache/reloads\n"
        "\t\tlet changed = false, changed_view = false;\n",
    ),
    (
        "\t\t\tif (want == null || readfile(f[1]) == want) continue;\n",
        "\t\t\tif (want == null || readfile(f[1]) == want) continue;  // in sync: no write/cache/reload\n",
    ),
    (
        "\t\t\tchanged = true;\n"
        "\t\t}\n"
        "\t\tif (changed) {\n"
        "\t\t\tctx.run('rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache; /etc/init.d/rpcd reload >/dev/null 2>&1');\n",
        "\t\t\tif (match(f[0], /\\.js$/)) changed_view = true; else changed = true;\n"
        "\t\t}\n"
        "\t\tif (changed_view)\n"
        "\t\t\tctx.log('LuCI bottom bar tab updated: the navbar page');\n"
        "\t\tif (changed) {\n"
        "\t\t\tctx.run('rm -rf /tmp/luci-indexcache* /tmp/luci-modulecache; /etc/init.d/rpcd reload >/dev/null 2>&1');\n",
    ),
]

WEBAPPS_PAIRS = [
    (
        "\tfunction ensure_installed() {\n\t\tlet changed = false, missing = [];\n",
        "\t// e5-plugins-sync-v1: single-source view symlink; identical targets skip writes/cache clear\n"
        "\tfunction ensure_installed() {\n"
        "\t\tlet changed = false, changed_view = false, missing = [];\n",
    ),
    (
        "\t\t\tif (readfile(f[1]) == want) continue;\n",
        "\t\t\tif (readfile(f[1]) == want) continue;  // in sync: no write/cache clear\n",
    ),
    (
        "\t\t\tchanged = true;\n"
        "\t\t}\n"
        "\t\tfor (let o in OLD)\n",
        "\t\t\tif (match(f[0], /\\.js$/)) changed_view = true; else changed = true;\n"
        "\t\t}\n"
        "\t\tfor (let o in OLD)\n",
    ),
    (
        "\t\tif (changed) {\n"
        "\t\t\t// (LuCI caches its menu)\n",
        "\t\tif (changed_view)\n"
        "\t\t\tctx.log('installed: LuCI view updated');\n"
        "\t\tif (changed) {\n"
        "\t\t\t// (LuCI caches its menu)\n",
    ),
]

BACKENDS = [
    (POWERMON_BACKEND, POWERMON_PAIRS, "powermon/backend.uc"),
    (NAVBAR_BACKEND, NAVBAR_PAIRS, "navbar/backend.uc"),
    (WEBAPPS_BACKEND, WEBAPPS_PAIRS, "webapps/backend.uc"),
]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    tmp = path + ".sync-new"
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


def patch_backend(path, pairs, label):
    s = read(path)
    if MARK in s:
        missing = [new for _old, new in pairs if new not in s]
        if missing:
            raise ValueError("%s: 标记存在但内容不完整" % label)
        print("%s: 已打过 e5-plugins-sync-v1，跳过" % label)
        return
    t = s
    for old, new in pairs:
        n = t.count(old)
        if n != 1:
            raise ValueError("%s: 锚点命中 %d 次（应为 1）: %r" % (label, n, old))
        t = t.replace(old, new, 1)
    if MARK not in t or t.count(MARK) < 1:
        raise ValueError("%s: 注入校验失败" % label)
    for _old, new in pairs:
        if new not in t:
            raise ValueError("%s: 新片段校验失败" % label)
    backup(path)
    write(path, t)
    print("%s: 已补（e5-plugins-sync-v1，单一真源/无谓同步防护）" % label)


def patch_views():
    for target, source in VIEW_LINKS:
        if not os.path.exists(source):
            raise ValueError("软链源不存在: %s" % source)
        if os.path.islink(target):
            real = os.path.realpath(target)
            if real == os.path.realpath(source):
                print("%s: 已是单一真源软链 -> %s，跳过" % (target, source))
                continue
            raise ValueError("%s 是软链但指向 %s（应为 %s）" % (target, real, source))
        if os.path.isdir(target):
            raise ValueError("%s 是目录，拒绝替换为软链" % target)
        if os.path.exists(target):
            backup(target)
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        tmp = target + ".sync-link-new"
        if os.path.lexists(tmp):
            os.unlink(tmp)
        os.symlink(source, tmp)
        os.replace(tmp, target)
        if not (os.path.islink(target) and os.readlink(target) == source):
            raise ValueError("%s 软链创建校验失败" % target)
        print("%s: 已软链 -> %s" % (target, source))


def revert():
    for path, _pairs, label in BACKENDS:
        src = os.path.join(BACKUP, path.lstrip("/"))
        if os.path.exists(src):
            shutil.copy2(src, path)
            print("恢复 %s" % path)
        else:
            print("没有备份，跳过 %s" % path)
    for target, _source in VIEW_LINKS:
        src = os.path.join(BACKUP, target.lstrip("/"))
        if not os.path.exists(src):
            print("没有备份，跳过 %s" % target)
            continue
        if os.path.islink(target) or os.path.isfile(target):
            os.unlink(target)
        elif os.path.exists(target):
            raise ValueError("%s 不是文件也不是软链，拒绝恢复" % target)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(src, target)
        print("恢复 %s" % target)


if REVERT:
    revert()
else:
    rc = 0
    for path, pairs, label in BACKENDS:
        try:
            patch_backend(path, pairs, label)
        except Exception as e:
            print("patch-plugins-sync: 出错，未写入（%s）" % (e,))
            rc = 1
    try:
        patch_views()
    except Exception as e:
        print("patch-plugins-sync: 出错，未完成（%s）" % (e,))
        rc = 1
    sys.exit(rc)
