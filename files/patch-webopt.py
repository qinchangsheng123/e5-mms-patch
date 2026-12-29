#!/usr/bin/env python3
"""信息屏 Web 轻量优化补丁（轮询瘦身 + ?viewer=1 只读保护 + 静态防缓存）。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-webopt.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-webopt.py --revert   # 用 /root/e5-backup/webopt-20261229/ 恢复

改动两处（幂等锚点替换，缺锚点或校验失败不写半成品）：
  1. /usr/share/e5-infoscreen/www/app.js：
     - const POLL_AWAKE = 2000;  -> 4000;
     - const POLL_BLANK = 5000;  -> 15000;
     只改这两个常量定义，保留 hotspotdata 插件的 poll-patch 块与
     `hotspotdataBlankPoll() : POLL_AWAKE` 轮询行原样不动。
  2. /usr/share/e5-infoscreen/www/index.html：
     - 在 <head> 最前注入极简 ?viewer=1 只读保护脚本：仅当 URL 查询串含
       viewer=1 时拦截对 /api/backlight、/api/key、/api/vibrate、/api/volume
       的 POST，并把 GET /api/status 的 screen.lock_enabled=false, idle=0,
       touch=true, awake=true；实体屏访问 `/` 不带参数时脚本立即返回，
       100% 零介入；
     - 将 powermon-card.js 引用补上版本防缓存参数 ?v=20261229。

备份与回滚：
  原文件按绝对路径镜像保存在 /root/e5-backup/webopt-20261229/；
  --revert 从该目录恢复 index.html 与 app.js（不影响其它补丁）。
"""
import os
import shutil
import sys

BACKUP = "/root/e5-backup/webopt-20261229"
INDEX = "/usr/share/e5-infoscreen/www/index.html"
APP = "/usr/share/e5-infoscreen/www/app.js"
REVERT = "--revert" in sys.argv

MARK_VIEWER = "e5-webopt-viewer-v1"
POWERMON_OLD = '<script src="powermon-card.js"></script>'
POWERMON_NEW = '<script src="powermon-card.js?v=20261229"></script>'

POLL_AWAKE_OLD = "const POLL_AWAKE = 2000;"
POLL_AWAKE_NEW = "const POLL_AWAKE = 4000;"
POLL_BLANK_OLD = "const POLL_BLANK = 5000;"
POLL_BLANK_NEW = "const POLL_BLANK = 15000;"

HOTSPOT_POLL_OLD = "pollTimer = setTimeout(poll, blank ? POLL_BLANK : POLL_AWAKE);"
HOTSPOT_POLL_NEW = "pollTimer = setTimeout(poll, blank ? hotspotdataBlankPoll() : POLL_AWAKE);"

HEAD_ANCHOR = "<head>\n"

VIEWER_SCRIPT = """<script>/* e5-webopt-viewer-v1 */
(function () {
  if (!/(?:[?&])viewer=1(?:&|$)/.test(location.search)) return;
  var BLOCK = {'/api/backlight': 1, '/api/key': 1, '/api/vibrate': 1, '/api/volume': 1};
  function pathOf(u) {
    try { return new URL(String(u), location.href).pathname; } catch (e) { return String(u).split('?')[0]; }
  }
  var origFetch = window.fetch ? window.fetch.bind(window) : null;
  if (origFetch) {
    window.fetch = function (input, init) {
      var method = 'GET';
      try {
        if (init && init.method) method = String(init.method).toUpperCase();
        else if (input && typeof input === 'object' && input.method) method = String(input.method).toUpperCase();
      } catch (e) {}
      var url = '';
      try { url = typeof input === 'string' ? input : ((input && input.url) || ''); } catch (e) {}
      var path = pathOf(url);
      if (method !== 'GET' && method !== 'HEAD' && BLOCK[path]) {
        return Promise.resolve(new Response('{}', {status: 200, headers: {'Content-Type': 'application/json'}}));
      }
      if (method === 'GET' && path === '/api/status') {
        return origFetch(input, init).then(function (r) {
          return r.text().then(function (txt) {
            try {
              var j = JSON.parse(txt);
              if (j && typeof j === 'object') {
                j.screen = Object.assign({}, j.screen || {}, {lock_enabled: false, idle: 0, touch: true, awake: true});
              }
              return new Response(JSON.stringify(j), {status: r.status, statusText: r.statusText, headers: {'Content-Type': 'application/json'}});
            } catch (e) {
              return new Response(txt, {status: r.status, statusText: r.statusText, headers: {'Content-Type': 'application/json'}});
            }
          });
        });
      }
      return origFetch(input, init);
    };
  }
  if (navigator.sendBeacon) {
    var origBeacon = navigator.sendBeacon.bind(navigator);
    navigator.sendBeacon = function (url, data) {
      try { if (BLOCK[pathOf(url)]) return true; } catch (e) {}
      return origBeacon(url, data);
    };
  }
})();
</script>
"""


def count(s, sub):
    return s.count(sub)


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write(path, text):
    tmp = path + ".webopt-new"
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
        return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(path, dst)
    return dst


def patch_index():
    s = read(INDEX)
    t = s
    if MARK_VIEWER in t:
        if count(t, MARK_VIEWER) != 1:
            raise ValueError("index.html viewer 标记重复")
    else:
        if count(t, HEAD_ANCHOR) != 1:
            raise ValueError("index.html <head> 锚点命中 %d 次（应为 1）" % count(t, HEAD_ANCHOR))
        t = t.replace(HEAD_ANCHOR, HEAD_ANCHOR + VIEWER_SCRIPT, 1)

    if POWERMON_NEW in t:
        if count(t, POWERMON_NEW) != 1:
            raise ValueError("index.html powermon-card 防缓存锚点重复")
    elif POWERMON_OLD in t:
        if count(t, POWERMON_OLD) != 1:
            raise ValueError("index.html powermon-card 锚点命中 %d 次（应为 1）" % count(t, POWERMON_OLD))
        t = t.replace(POWERMON_OLD, POWERMON_NEW, 1)
    else:
        raise ValueError("index.html 缺少 powermon-card.js 脚本锚点")

    if MARK_VIEWER not in t or POWERMON_NEW not in t:
        raise ValueError("index.html 注入校验失败")
    if t == s:
        print("index.html: 已打过 e5-webopt-viewer-v1（?viewer=1 只读保护 + powermon-card.js?v=20261229 防缓存），跳过")
        return
    backup(INDEX)
    write(INDEX, t)
    print("index.html: 已补（?viewer=1 只读保护 + powermon-card.js?v=20261229 防缓存）")


def patch_app():
    s = read(APP)
    t = s
    hotspot_old = count(t, HOTSPOT_POLL_OLD)
    hotspot_new = count(t, HOTSPOT_POLL_NEW)
    if hotspot_old + hotspot_new != 1:
        raise ValueError("app.js hotspotdata 轮询锚点异常: old=%d new=%d" % (hotspot_old, hotspot_new))

    awake_old = count(t, POLL_AWAKE_OLD)
    awake_new = count(t, POLL_AWAKE_NEW)
    blank_old = count(t, POLL_BLANK_OLD)
    blank_new = count(t, POLL_BLANK_NEW)
    if awake_old == 0 and blank_old == 0 and awake_new == 1 and blank_new == 1:
        print("app.js: 已打过 e5-webopt-v1（POLL_AWAKE=4000 / POLL_BLANK=15000，hotspotdata 锚点完好），跳过")
        return
    if not (awake_old == 1 and blank_old == 1 and awake_new == 0 and blank_new == 0):
        raise ValueError("app.js POLL 锚点异常: awake old/new=%d/%d blank old/new=%d/%d"
                         % (awake_old, awake_new, blank_old, blank_new))

    t = t.replace(POLL_AWAKE_OLD, POLL_AWAKE_NEW, 1)
    t = t.replace(POLL_BLANK_OLD, POLL_BLANK_NEW, 1)

    if count(t, POLL_AWAKE_NEW) != 1 or count(t, POLL_BLANK_NEW) != 1:
        raise ValueError("app.js POLL 注入校验失败")
    if count(t, POLL_AWAKE_OLD) != 0 or count(t, POLL_BLANK_OLD) != 0:
        raise ValueError("app.js POLL 旧值残留")
    if count(t, HOTSPOT_POLL_OLD) + count(t, HOTSPOT_POLL_NEW) != 1:
        raise ValueError("app.js hotspotdata 锚点被破坏")
    if t == s:
        print("app.js: 已打过 e5-webopt-v1，跳过")
        return
    backup(APP)
    write(APP, t)
    print("app.js: 已补（POLL_AWAKE 2000->4000 / POLL_BLANK 5000->15000，hotspotdata 锚点完好）")


def revert():
    for path in (INDEX, APP):
        src = os.path.join(BACKUP, path.lstrip("/"))
        if os.path.exists(src):
            shutil.copy2(src, path)
            print("恢复 %s" % path)
        else:
            print("没有备份，跳过 %s" % path)


if REVERT:
    revert()
else:
    rc = 0
    for fn in (patch_index, patch_app):
        try:
            fn()
        except Exception as e:
            print("patch-webopt: 出错，未写入（%s）" % (e,))
            rc = 1
    sys.exit(rc)
