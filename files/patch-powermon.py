#!/usr/bin/env python3
"""功率监测 cc_mah + 真实 OCV 电量接入补丁（批次 B + 步骤 2 优化）。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-powermon.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-powermon.py --revert   # 用 /root/e5-backup/powermon/ 恢复
    python3 /etc/e5/mms/patch-powermon.py --revert --full
                                                     # 强制按 /root/e5-backup/powermon/ 全量恢复

改动四处（均为幂等锚点替换，缺锚点跳过不写半成品；兼容从旧版 e5-cc-range
文件平滑升级，不破坏旧功能）：
  1. backend.uc：status() 只读 /tmp/e5-power-summary.json，返回 cc_range（缺文件为 null）。
  2. powermon-card.js：信息屏卡片新增「cc_mah 拔线均流」一行（插线时标「上次拔线」）。
  3. plugins/powermon/luci/index.js 与 /www/luci-static/resources/view/powermon/index.js：
     LuCI 功率监测页读取同一摘要并显示「cc_mah 拔线均流」；两处保持内容一致，避免
     backend.ensure_installed() 用未打补丁的源件覆盖已打补丁的 LuCI 页面。
  4. e5-bat-ocv：backend 透出 battery_ocv（缺省 null）；信息屏卡片与 LuCI 新增
     「真实电量（OCV）」一行（OCV V / 估算 % / 已停充(reason) 或 充电中）；
     所有面向人眼的电压文案统一为 V（如 OCV 3.91 V、停充阈值 4.05 V），底层 JSON
     字段（ocv_mv/stop_ocv_mv/v_avg_mv）保持兼容不变。
  5. e5-w2-unified-v1：backend 的 running() 在检测到 /var/run/powermon.unified
     且其中 PID 指向存活的 e5-powersam 时返回 true；ensure_installed() 在统一
     采样器接管期间不再 enable/start/restart 独立 /etc/init.d/powermon 服务。
     兼容从已打 e5-alg-v2（及 W1 e5-plugins-sync-v1）的版本平滑升级；--revert
     优先从 /root/e5-backup/webopt-w2-20261229/ 还原 Wave 2 前的 backend.uc。
"""
import os
import shutil
import sys

BACKUP = "/root/e5-backup/powermon"
W2_BACKUP = "/root/e5-backup/webopt-w2-20261229"
REVERT = "--revert" in sys.argv
FULL_REVERT = "--full" in sys.argv
MARK = "e5-cc-range"
MARK_OCV = "e5-bat-ocv"
MARK_ALG = "e5-alg-v2"
MARK_W2 = "e5-w2-unified-v1"

BACKEND = "/usr/share/e5-infoscreen/www/plugins/powermon/backend.uc"
CARD = "/usr/share/e5-infoscreen/www/powermon-card.js"
LUCI_SRC = "/usr/share/e5-infoscreen/www/plugins/powermon/luci/index.js"
LUCI_DST = "/www/luci-static/resources/view/powermon/index.js"
TARGETS = (BACKEND, CARD, LUCI_SRC, LUCI_DST)

BACKEND_ANCHOR = "\tfunction status() {\n"
BACKEND_FN = (
    "\t// e5-cc-range: read lightweight cc_mah summary written by e5-powersam\n"
    "\tfunction cc_range() {\n"
    "\t\tlet s = null;\n"
    "\t\ttry { s = json(readfile('/tmp/e5-power-summary.json') ?? 'null'); } catch (e) {}\n"
    "\t\treturn (type(s) == 'object' && s?.cc_range != null) ? s.cc_range : null;\n"
    "\t}\n"
    "\n"
)
BACKEND_RET_BEFORE = (
    "\t\treturn { now, avg5: n5 ? int(sum5 / n5) : null, charts, avg, session: session(day, now),\n"
    "\t\t\tcapacity_mah: capacity_mah(), samples: n, service: running() };\n"
)
BACKEND_RET_AFTER = (
    "\t\treturn { now, avg5: n5 ? int(sum5 / n5) : null, charts, avg, session: session(day, now),\n"
    "\t\t\tcapacity_mah: capacity_mah(), samples: n, service: running(), cc_range: cc_range() };\n"
)
 
BACKEND_OCV_FN = (
    "\t// e5-bat-ocv: real OCV battery estimate + e5-charge stop state (from e5-powersam summary)\n"
    "\tfunction battery_ocv() {\n"
    "\t\tlet s = null;\n"
    "\t\ttry { s = json(readfile('/tmp/e5-power-summary.json') ?? 'null'); } catch (e) {}\n"
    "\t\treturn (type(s) == 'object' && s?.battery_ocv != null) ? s.battery_ocv : null;\n"
    "\t}\n"
    "\n"
)
BACKEND_RET_OCV_BEFORE = (
    "\t\t\tcapacity_mah: capacity_mah(), samples: n, service: running(), cc_range: cc_range() };\n"
)
BACKEND_RET_OCV_AFTER = (
    "\t\t\tcapacity_mah: capacity_mah(), samples: n, service: running(), cc_range: cc_range(), battery_ocv: battery_ocv() };\n"
)

CARD_BEFORE = (
    "\t\t$('pm-now').innerHTML =\n"
    "\t\t\t`<div class=\"pm-row\">${big}<span class=\"sub\">${v}</span></div>` +\n"
    "\t\t\t`<div class=\"pm-row sub\"><span>${line}</span><span>${avg}</span></div>`;\n"
)
CARD_AFTER = (
    "\t\t// e5-cc-range: cc_mah real unplugged average (from e5-powersam summary)\n"
    "\t\tconst cr = st.cc_range && st.cc_range.ma != null ? st.cc_range : null;\n"
    "\t\tconst ccLine = cr ? `<div class=\"pm-row sub\"><span>${T({ zh: 'cc_mah 拔线均流（', en: 'cc_mah unplugged avg (' })}${T({ zh: (cr.is_current && !x.plugged) ? '本次拔线' : '上次拔线', en: (cr.is_current && !x.plugged) ? 'current' : 'last unplugged' })}${T({ zh: '）', en: ')' })}</span><span>${cr.ma} mA · ${cr.mw} mW · ${cr.hours} h</span></div>` : '';\n"
    "\t\t$('pm-now').innerHTML =\n"
    "\t\t\t`<div class=\"pm-row\">${big}<span class=\"sub\">${v}</span></div>` +\n"
    "\t\t\t`<div class=\"pm-row sub\"><span>${line}</span><span>${avg}</span></div>` + ccLine;\n"
)
CARD_OCV_INSERT = (
    "\t\t// e5-bat-ocv: real OCV battery estimate and e5-charge stop state (from e5-powersam summary)\n"
    "\t\tconst bo = st.battery_ocv && st.battery_ocv.ocv_mv != null ? st.battery_ocv : null;\n"
    "\t\tconst boLine = bo ? `<div class=\"pm-row sub\"><span>${T({ zh: '真实电量（OCV）', en: 'True battery (OCV)' })}</span><span>OCV ${bo.ocv_mv} mV (~${bo.ocv_pct}%) · ${bo.stopped == 1 ? T({ zh: '已停充', en: 'stopped' }) + '(' + escp(bo.reason ?? 'unknown') + ')' : T({ zh: '充电中', en: 'charging' })}${bo.stop_ocv_mv ? ' · ' + T({ zh: '阈值 ', en: 'limit ' }) + bo.stop_ocv_mv + ' mV' : ''}</span></div>` : '';\n"
)
CARD_OCV_AFTER = CARD_AFTER.replace(
    "\t\t$('pm-now').innerHTML =\n",
    CARD_OCV_INSERT + "\t\t$('pm-now').innerHTML =\n",
).replace("+ ccLine;\n", "+ ccLine + boLine;\n")

LUCI_CSV_BEFORE = "const CSV = '/tmp/powermon/samples.csv';\n"
LUCI_CSV_AFTER = (
    "const CSV = '/tmp/powermon/samples.csv';\n"
    "const SUMMARY = '/tmp/e5-power-summary.json'; // e5-cc-range\n"
)
LUCI_KIND_BEFORE = "function kind(x) {\n"
LUCI_PARSE_SUMMARY = (
    "function parseSummary(text) { // e5-cc-range\n"
    "\ttry {\n"
    "\t\tconst s = JSON.parse(text || 'null');\n"
    "\t\treturn s && s.cc_range && s.cc_range.ma != null ? s.cc_range : null;\n"
    "\t} catch (e) { return null; }\n"
    "}\n"
    "\n"
)
LUCI_DESIGN_BEFORE = "\tdesignMah: null,\n"
LUCI_DESIGN_AFTER = "\tdesignMah: null,\n\tccRange: null,\n"
LUCI_LOAD_BEFORE = (
    "\tload: function() {\n"
    "\t\treturn Promise.all([\n"
    "\t\t\tL.resolveDefault(fs.read_direct(CSV, 'text'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read('/sys/class/power_supply/battery/charge_full_design'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read('/sys/class/power_supply/battery/charge_full'), '')\n"
    "\t\t]);\n"
    "\t},\n"
)
LUCI_LOAD_AFTER = (
    "\tload: function() {\n"
    "\t\treturn Promise.all([\n"
    "\t\t\tL.resolveDefault(fs.read_direct(CSV, 'text'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read('/sys/class/power_supply/battery/charge_full_design'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read('/sys/class/power_supply/battery/charge_full'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read_direct(SUMMARY, 'text'), '')\n"
    "\t\t]);\n"
    "\t},\n"
)
LUCI_RENDER_BEFORE = "\t\tthis.samples = parse(data[0]);\n"
LUCI_RENDER_AFTER = "\t\tthis.samples = parse(data[0]);\n\t\tthis.ccRange = parseSummary(data[3]);\n"
LUCI_NOW_BEFORE = "\t\tthis.now = E('div', { style: 'margin:.5em 0 1em' });\n"
LUCI_NOW_AFTER = (
    "\t\tthis.now = E('div', { style: 'margin:.5em 0 1em' });\n"
    "\t\tthis.cc = E('div', { style: 'margin:-.4em 0 1em' });\n"
)
LUCI_ARRAY_BEFORE = "\t\t\tthis.now,\n"
LUCI_ARRAY_AFTER = "\t\t\tthis.now,\n\t\t\tthis.cc,\n"
LUCI_NOW_END_BEFORE = "fmtTime(x.t, true));\n\t},\n"
LUCI_NOW_END_AFTER = "fmtTime(x.t, true));\n\t\tthis.renderCC(x);\n\t},\n"
LUCI_REFRESH_BEFORE = (
    "\trefresh: function() {\n"
    "\t\treturn L.resolveDefault(fs.read_direct(CSV, 'text'), '').then((text) => {\n"
    "\t\t\tthis.samples = parse(text);\n"
    "\t\t\tthis.renderNow(); this.drawChart(); this.renderStats();\n"
    "\t\t});\n"
    "\t},\n"
)
LUCI_REFRESH_AFTER = (
    "\trefresh: function() {\n"
    "\t\treturn Promise.all([\n"
    "\t\t\tL.resolveDefault(fs.read_direct(CSV, 'text'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read_direct(SUMMARY, 'text'), '')\n"
    "\t\t]).then(([text, summary]) => {\n"
    "\t\t\tthis.samples = parse(text);\n"
    "\t\t\tthis.ccRange = parseSummary(summary);\n"
    "\t\t\tthis.renderNow(); this.drawChart(); this.renderStats();\n"
    "\t\t});\n"
    "\t},\n"
)
LUCI_CC_METHOD = (
    "\trenderCC: function(x) { // e5-cc-range\n"
    "\t\tif (!this.cc) return;\n"
    "\t\tconst c = this.ccRange;\n"
    "\t\tif (!c) { this.cc.textContent = ''; return; }\n"
    "\t\tthis.cc.textContent = 'cc_mah 拔线均流：' + c.ma + ' mA / ' + c.mw + ' mW · ' + c.hours + ' h'\n"
    "\t\t\t+ ' · Δcc_mah ' + c.delta_cc_mah + ' mAh' + ' · 均压 ' + (c.v_avg_mv / 1000).toFixed(2) + ' V（'\n"
    "\t\t\t+ ((c.is_current && x && !x.plugged) ? '本次拔线' : '上次拔线') + '）';\n"
    "\t},\n"
    "\n"
)
LUCI_PARSE_BATTERY = (
    "function parseBatteryOcv(text) { // e5-bat-ocv\n"
    "\ttry {\n"
    "\t\tconst s = JSON.parse(text || 'null');\n"
    "\t\treturn s && s.battery_ocv && s.battery_ocv.ocv_mv != null ? s.battery_ocv : null;\n"
    "\t} catch (e) { return null; }\n"
    "}\n"
    "\n"
)
LUCI_BO_PROP_BEFORE = "\tccRange: null,\n"
LUCI_BO_PROP_AFTER = "\tccRange: null,\n\tbatteryOcv: null,\n"
LUCI_BO_RENDER_BEFORE = "\t\tthis.ccRange = parseSummary(data[3]);\n"
LUCI_BO_RENDER_AFTER = (
    "\t\tthis.ccRange = parseSummary(data[3]);\n"
    "\t\tthis.batteryOcv = parseBatteryOcv(data[3]);\n"
)
LUCI_BO_NOW_BEFORE = "\t\tthis.cc = E('div', { style: 'margin:-.4em 0 1em' });\n"
LUCI_BO_NOW_AFTER = (
    "\t\tthis.cc = E('div', { style: 'margin:-.4em 0 1em' });\n"
    "\t\tthis.bo = E('div', { style: 'margin:-.4em 0 1em' });\n"
)
LUCI_BO_ARRAY_BEFORE = "\t\t\tthis.now,\n\t\t\tthis.cc,\n"
LUCI_BO_ARRAY_AFTER = "\t\t\tthis.now,\n\t\t\tthis.cc,\n\t\t\tthis.bo,\n"
LUCI_BO_NOW_END_BEFORE = "\t\tthis.renderCC(x);\n\t},\n"
LUCI_BO_NOW_END_AFTER = (
    "\t\tthis.renderCC(x);\n"
    "\t\tthis.renderBatteryOcv(x);\n"
    "\t},\n"
)
LUCI_BO_REFRESH_BEFORE = "\t\t\tthis.ccRange = parseSummary(summary);\n"
LUCI_BO_REFRESH_AFTER = (
    "\t\t\tthis.ccRange = parseSummary(summary);\n"
    "\t\t\tthis.batteryOcv = parseBatteryOcv(summary);\n"
)
LUCI_BO_METHOD = (
    "\trenderBatteryOcv: function(x) { // e5-bat-ocv\n"
    "\t\tif (!this.bo) return;\n"
    "\t\tconst b = this.batteryOcv;\n"
    "\t\tif (!b || b.ocv_mv == null) { this.bo.textContent = ''; return; }\n"
    "\t\tthis.bo.textContent = '真实电量（OCV）：OCV ' + b.ocv_mv + ' mV (~' + b.ocv_pct + '%) · '\n"
    "\t\t\t+ (b.stopped == 1 ? '已停充(' + (b.reason || 'unknown') + ')' : '充电中')\n"
    "\t\t\t+ (b.stop_ocv_mv ? ' · 停充阈值 ' + b.stop_ocv_mv + ' mV' : '');\n"
    "\t},\n"
    "\n"
)

# ---- e5-alg-v2: usable_mah / battery_spec / real-SOC charge predictions ----
BACKEND_SPEC_ANCHOR = "\t// the battery's capacity, mAh (the gauge's full charge, else its design)\n"
BACKEND_SPEC_FN = (
    "\t// e5-alg-v2: battery spec from e5-powersam summary (3000mAh/11.4Wh, usable_mah)\n"
    "\tfunction battery_spec() {\n"
    "\t\tlet s = null;\n"
    "\t\ttry { s = json(readfile('/tmp/e5-power-summary.json') ?? 'null'); } catch (e) {}\n"
    "\t\treturn (type(s) == 'object' && s?.battery_spec != null) ? s.battery_spec : null;\n"
    "\t}\n"
    "\n"
)
BACKEND_EARLY_FNS = BACKEND_SPEC_FN + BACKEND_OCV_FN
BACKEND_CAP_BEFORE = (
    "\tfunction capacity_mah() {\n"
    "\t\tfor (let f in [ 'charge_full', 'charge_full_design' ]) {\n"
    "\t\t\tlet v = +trim(readfile(`${BAT}/${f}`) ?? '');\n"
    "\t\t\tif (v > 0) return int(v / 1000);\n"
    "\t\t}\n"
    "\t\treturn null;\n"
    "\t}\n"
)
BACKEND_CAP_AFTER = (
    "\tfunction capacity_mah() {\n"
    "\t\t// e5-alg-v2: prefer calibrated usable_mah; fallback 3000 mAh nameplate\n"
    "\t\tlet sp = battery_spec();\n"
    "\t\tif (sp && sp.usable_mah != null && +sp.usable_mah > 0)\n"
    "\t\t\treturn int(sp.usable_mah);\n"
    "\t\treturn 3000;\n"
    "\t}\n"
)
BACKEND_SESSION_R_BEFORE = "\t\t\tpct_per_hour: null, full_minutes: null\n"
BACKEND_SESSION_R_AFTER = "\t\t\tpct_per_hour: null, full_minutes: null, stop80_minutes: null, soc_source: null\n"
BACKEND_PCT_BEFORE = (
    "\t\tif (a.battery != null && b.battery != null && b.t - a.t >= 600)\n"
    "\t\t\tr.pct_per_hour = int((b.battery - a.battery) * 36000.0 / (b.t - a.t)) / 10.0;\n"
)
BACKEND_PCT_AFTER = (
    "\t\tif (a.fgu != null && b.fgu != null && b.t - a.t >= 600)\n"
    "\t\t\tr.pct_per_hour = int((b.fgu - a.fgu) * 3600.0 / (b.t - a.t)) / 10.0;\n"
    "\t\telse if (a.battery != null && b.battery != null && b.t - a.t >= 600)\n"
    "\t\t\tr.pct_per_hour = int((b.battery - a.battery) * 36000.0 / (b.t - a.t)) / 10.0;\n"
)
BACKEND_FULL_BEFORE = (
    "\t\t// to full, while charging: what is missing over the last 5 minutes' current\n"
    "\t\tif (r.active && kind(now) == 'charging' && now.battery != null && now.battery < 100) {\n"
    "\t\t\tlet cap = capacity_mah(), s5 = 0, n5 = 0;\n"
    "\t\t\tfor (let k = end; k >= start && day[k].t > now.t - 300; k--)\n"
    "\t\t\t\tif (kind(day[k]) == 'charging') { s5 += day[k].ma; n5++; }\n"
    "\t\t\tif (cap && n5 && s5 / n5 > 0)\n"
    "\t\t\t\tr.full_minutes = int((100 - now.battery) / 100.0 * cap / (s5 / n5) * 60);\n"
    "\t\t}\n"
)
BACKEND_FULL_AFTER = (
    "\t\t// e5-alg-v2: real SOC (OCV first, then fgu) + usable_mah for full / 80% stop predictions\n"
    "\t\tlet bo = battery_ocv(), soc = null;\n"
    "\t\tif (bo && bo.ocv_pct != null) { soc = +bo.ocv_pct; r.soc_source = 'ocv'; }\n"
    "\t\telse if (now.fgu != null) { soc = now.fgu / 10.0; r.soc_source = 'fgu'; }\n"
    "\t\tif (r.active && kind(now) == 'charging' && soc != null) {\n"
    "\t\t\tlet cap = capacity_mah(), s5 = 0, n5 = 0;\n"
    "\t\t\tfor (let k = end; k >= start && day[k].t > now.t - 300; k--)\n"
    "\t\t\t\tif (kind(day[k]) == 'charging') { s5 += day[k].ma; n5++; }\n"
    "\t\t\tif (cap && n5 && s5 / n5 > 0) {\n"
    "\t\t\t\tif (soc < 100)\n"
    "\t\t\t\t\tr.full_minutes = int((100 - soc) / 100.0 * cap / (s5 / n5) * 60);\n"
    "\t\t\t\tif (soc < 80)\n"
    "\t\t\t\t\tr.stop80_minutes = int((80 - soc) / 100.0 * cap / (s5 / n5) * 60);\n"
    "\t\t\t\telse\n"
    "\t\t\t\t\tr.stop80_minutes = 0;\n"
    "\t\t\t}\n"
    "\t\t}\n"
)
BACKEND_RET_ALG_BEFORE = "\t\t\tcapacity_mah: capacity_mah(), samples: n, service: running(), cc_range: cc_range(), battery_ocv: battery_ocv() };\n"
BACKEND_RET_ALG_AFTER = "\t\t\tcapacity_mah: capacity_mah(), samples: n, service: running(), cc_range: cc_range(), battery_ocv: battery_ocv(), battery_spec: battery_spec() };\n"

# ---- e5-w2-unified-v1: unified sampler marker + no legacy powermon service ----
BACKEND_W2_RUN_BEFORE = (
    "\tfunction running() {\n"
    "\t\tlet s = ctx.ubus('service', 'list', { name: 'powermon' })?.['powermon'];\n"
    "\t\tfor (let name, inst in (s?.instances ?? {}))\n"
    "\t\t\tif (inst?.running) return true;\n"
    "\t\treturn false;\n"
    "\t}\n"
)
BACKEND_W2_RUN_AFTER = (
    "\t// e5-w2-unified-v1: unified sampler owns powermon sampling\n"
    "\t// (marker holds e5-powersam PID; binary marker covers the boot window before S98)\n"
    "\tfunction unified_owner() {\n"
    "\t\tif (readfile('/var/run/powermon.unified') != null) return true;\n"
    "\t\tlet bin = readfile('/usr/sbin/e5-powersam') ?? '';\n"
    "\t\treturn index(bin, 'powermon.unified') >= 0;\n"
    "\t}\n"
    "\n"
    "\tfunction unified_alive() {\n"
    "\t\tlet pid = +trim(readfile('/var/run/powermon.unified') ?? '');\n"
    "\t\tif (!(pid > 0)) return false;\n"
    "\t\tlet cmd = readfile(`/proc/${pid}/cmdline`) ?? '';\n"
    "\t\t// (ucode regex stops at NUL; split cmdline args instead)\n"
    "\t\tfor (let a in split(cmd, '\\x00'))\n"
    "\t\t\tif (index(a, 'e5-powersam') >= 0) return true;\n"
    "\t\treturn false;\n"
    "\t}\n"
    "\n"
    "\tfunction running() {\n"
    "\t\tif (unified_alive()) return true;\n"
    "\t\tlet s = ctx.ubus('service', 'list', { name: 'powermon' })?.['powermon'];\n"
    "\t\tfor (let name, inst in (s?.instances ?? {}))\n"
    "\t\t\tif (inst?.running) return true;\n"
    "\t\treturn false;\n"
    "\t}\n"
)
BACKEND_W2_INIT_BEFORE = (
    "\t\tif (changed_init) {\n"
    "\t\t\tctx.run(`'${INIT}' enable; '${INIT}' restart >/dev/null 2>&1`);\n"
    "\t\t\tctx.log('sampler installed');\n"
    "\t\t}\n"
)
BACKEND_W2_INIT_AFTER = (
    "\t\t// e5-w2-unified-v1: unified e5-powersam owns powermon sampling\n"
    "\t\tif (changed_init) {\n"
    "\t\t\tif (unified_owner())\n"
    "\t\t\t\tctx.run(`'${INIT}' disable >/dev/null 2>&1`);\n"
    "\t\t\telse {\n"
    "\t\t\t\tctx.run(`'${INIT}' enable; '${INIT}' restart >/dev/null 2>&1`);\n"
    "\t\t\t\tctx.log('sampler installed');\n"
    "\t\t\t}\n"
    "\t\t}\n"
)
BACKEND_W2_ELSE_START_BEFORE = "\t\telse if (!running())\n"
BACKEND_W2_ELSE_START_AFTER = "\t\telse if (!unified_owner() && !running())\n"
BACKEND_W2_ELSE_RESTART_BEFORE = (
    "\t\telse if (readfile(`${DIR}/service.sh`) != readfile('/var/run/powermon.running'))\n"
)
BACKEND_W2_ELSE_RESTART_AFTER = (
    "\t\telse if (!unified_owner() && readfile(`${DIR}/service.sh`) != readfile('/var/run/powermon.running'))\n"
)

CARD_V_BEFORE = "\t\tconst v = `${x.ma} mA · ${(x.mv / 1000).toFixed(2)} V${x.battery != null ? ' · ' + x.battery + '%' : ''}`;\n"
CARD_V_AFTER = "\t\tconst v = `${x.ma} mA · ${(x.mv / 1000).toFixed(2)} V${x.battery != null ? ' · ' + T({ zh: '系统显示 ', en: 'gauge ' }) + x.battery + '%' : ''}`;\n"
CARD_BO_BEFORE = CARD_OCV_INSERT
CARD_BO_AFTER = (
    "\t\t// e5-bat-ocv + e5-alg-v2: real OCV battery estimate, stop state, temp warning\n"
    "\t\tconst bo = st.battery_ocv && st.battery_ocv.ocv_mv != null ? st.battery_ocv : null;\n"
    "\t\tconst boLine = bo ? `<div class=\"pm-row sub\"><span>${T({ zh: '真实电量（OCV）', en: 'True battery (OCV)' })}</span><span>OCV ${(bo.ocv_mv / 1000).toFixed(2)} V (~${bo.ocv_pct}%) · ${bo.stopped == 1 ? T({ zh: '已停充', en: 'stopped' }) + '(' + escp(bo.reason ?? 'unknown') + ')' : T({ zh: '充电中', en: 'charging' })}${bo.stop_ocv_mv ? ' · ' + T({ zh: '阈值 ', en: 'limit ' }) + (bo.stop_ocv_mv / 1000).toFixed(2) + ' V' : ''}${bo.temp_warn ? ' · ' + T({ zh: '低温偏差', en: 'low-temp bias' }) : ''}</span></div>` : '';\n"
    "\t\t// e5-alg-v2: rated 3000mAh/11.4Wh, calibrated usable_mah, full / 80->20% days\n"
    "\t\tconst sp = st.battery_spec || null;\n"
    "\t\tconst spLine = sp ? `<div class=\"pm-row sub\"><span>${T({ zh: '电池规格', en: 'Battery' })}</span><span>${T({ zh: '额定 ', en: 'rated ' })}${sp.rated_mah} mAh / ${sp.rated_wh} Wh · ${T({ zh: '可用 ', en: 'usable ' })}${sp.usable_mah} mAh${sp.calib_segments != null ? ' (' + sp.calib_segments + T({ zh: ' 段校准', en: ' seg' }) + ')' : ''}${sp.usable_wh != null ? ' / ' + sp.usable_wh + ' Wh' : ''}</span></div>` : '';\n"
    "\t\tconst daysLine = sp && sp.full_days != null ? `<div class=\"pm-row sub\"><span>${T({ zh: '可用天数', en: 'Runtime' })}</span><span>${T({ zh: '满电约 ', en: 'full ' })}${sp.full_days} ${T({ zh: '天', en: 'd' })} · 80→20% ${sp.window_80_20_days != null ? sp.window_80_20_days + ' ' + T({ zh: '天', en: 'd' }) : '—'}</span></div>` : '';\n"
)
CARD_HTML_BEFORE = "\t\t\t`<div class=\"pm-row sub\"><span>${line}</span><span>${avg}</span></div>` + ccLine + boLine;\n"
CARD_HTML_AFTER = "\t\t\t`<div class=\"pm-row sub\"><span>${line}</span><span>${avg}</span></div>` + ccLine + boLine + spLine + daysLine;\n"
CARD_BAT_ROW_BEFORE = "\t\tif (s.from != null && s.to != null) rows.push([T({ zh: '电量', en: 'Battery' }), `${s.from}% → ${s.to}%`]);\n"
CARD_BAT_ROW_AFTER = "\t\tif (s.from != null && s.to != null) rows.push([T({ zh: '系统显示电量', en: 'Gauge battery' }), `${s.from}% → ${s.to}%`]);\n"
CARD_FULL_ROW_BEFORE = "\t\tif (s.full_minutes != null) rows.push([T({ zh: '预计充满', en: 'Full in' }), T({ zh: '约 ', en: 'about ' }) + minutes(s.full_minutes)]);\n"
CARD_FULL_ROW_AFTER = (
    CARD_FULL_ROW_BEFORE
    + "\t\tif (s.stop80_minutes != null) rows.push([T({ zh: '距80%停充', en: 'To 80% stop' }), T({ zh: '约 ', en: 'about ' }) + minutes(s.stop80_minutes)]);\n"
)

LUCI_PARSE_SPEC = (
    "function parseBatterySpec(text) { // e5-alg-v2\n"
    "\ttry {\n"
    "\t\tconst s = JSON.parse(text || 'null');\n"
    "\t\treturn s && s.battery_spec ? s.battery_spec : null;\n"
    "\t} catch (e) { return null; }\n"
    "}\n"
    "\n"
)
LUCI_PROPS_BEFORE = "\tdesignMah: null,\n\tccRange: null,\n\tbatteryOcv: null,\n"
LUCI_PROPS_AFTER = "\tusableMah: 3000,\n\tbatterySpec: null,\n\tccRange: null,\n\tbatteryOcv: null,\n"
LUCI_LOAD_ALG_BEFORE = (
    "\tload: function() {\n"
    "\t\treturn Promise.all([\n"
    "\t\t\tL.resolveDefault(fs.read_direct(CSV, 'text'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read('/sys/class/power_supply/battery/charge_full_design'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read('/sys/class/power_supply/battery/charge_full'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read_direct(SUMMARY, 'text'), '')\n"
    "\t\t]);\n"
    "\t},\n"
)
LUCI_LOAD_ALG_AFTER = (
    "\tload: function() {\n"
    "\t\t// e5-alg-v2: only CSV + summary; usable_mah comes from backend battery_spec\n"
    "\t\treturn Promise.all([\n"
    "\t\t\tL.resolveDefault(fs.read_direct(CSV, 'text'), ''),\n"
    "\t\t\tL.resolveDefault(fs.read_direct(SUMMARY, 'text'), '')\n"
    "\t\t]);\n"
    "\t},\n"
)
LUCI_HOVER_BEFORE = "\t\t\t(best.mv / 1000).toFixed(2) + ' V  ' + (best.battery != null ? best.battery + '%  ' : '') + stateName(best);\n"
LUCI_HOVER_AFTER = "\t\t\t(best.mv / 1000).toFixed(2) + ' V  ' + (best.battery != null ? '系统显示 ' + best.battery + '%  ' : '') + stateName(best);\n"
LUCI_SLEEPS_BEFORE = "\t\tconst sl = sleeps(s, this.designMah, this.from(s));\n"
LUCI_SLEEPS_AFTER = "\t\tconst sl = sleeps(s, this.usableMah, this.from(s));\n"
LUCI_SLEEPS_CHART_BEFORE = "\t\tconst sl = sleeps(s, this.designMah, t0);\n"
LUCI_SLEEPS_CHART_AFTER = "\t\tconst sl = sleeps(s, this.usableMah, t0);\n"
LUCI_LIFE_BEFORE = "\t\tconst life = (ma) => this.designMah && ma > 0 ? (this.designMah / ma).toFixed(1) + ' 小时' : '—';\n"
LUCI_LIFE_AFTER = "\t\tconst life = (ma) => this.usableMah && ma > 0 ? (this.usableMah / ma).toFixed(1) + ' 小时' : '—';\n"
LUCI_NOW_BAT_BEFORE = "\t\t\tx.ma + ' mA · ' + (x.mv / 1000).toFixed(2) + ' V · ' + (x.battery != null ? x.battery + '% · ' : '') +\n"
LUCI_NOW_BAT_AFTER = "\t\t\tx.ma + ' mA · ' + (x.mv / 1000).toFixed(2) + ' V · ' + (x.battery != null ? '系统显示 ' + x.battery + '% · ' : '') +\n"
LUCI_NOW_CALL_BEFORE = "\t\tthis.renderCC(x);\n\t\tthis.renderBatteryOcv(x);\n\t},\n"
LUCI_NOW_CALL_AFTER = "\t\tthis.renderCC(x);\n\t\tthis.renderBatteryOcv(x);\n\t\tthis.renderBatterySpec(x);\n\t},\n"
LUCI_REFRESH_ALG_BEFORE = (
    "\t\t\tthis.ccRange = parseSummary(summary);\n"
    "\t\t\tthis.batteryOcv = parseBatteryOcv(summary);\n"
    "\t\t\tthis.renderNow(); this.drawChart(); this.renderStats();\n"
)
LUCI_REFRESH_ALG_AFTER = (
    "\t\t\tthis.ccRange = parseSummary(summary);\n"
    "\t\t\tthis.batteryOcv = parseBatteryOcv(summary);\n"
    "\t\t\tthis.batterySpec = parseBatterySpec(summary);\n"
    "\t\t\tthis.usableMah = this.batterySpec && this.batterySpec.usable_mah != null ? +this.batterySpec.usable_mah : 3000;\n"
    "\t\t\tthis.renderNow(); this.drawChart(); this.renderStats();\n"
)
LUCI_RENDER_ALG_BEFORE = (
    "\trender: function(data) {\n"
    "\t\tthis.samples = parse(data[0]);\n"
    "\t\tthis.ccRange = parseSummary(data[3]);\n"
    "\t\tthis.batteryOcv = parseBatteryOcv(data[3]);\n"
    "\t\tconst uah = parseInt((data[1] || data[2] || '').trim());\n"
    "\t\tthis.designMah = uah > 0 ? Math.round(uah / 1000) : null;\n"
)
LUCI_RENDER_ALG_AFTER = (
    "\trender: function(data) {\n"
    "\t\tthis.samples = parse(data[0]);\n"
    "\t\tthis.ccRange = parseSummary(data[1]);\n"
    "\t\tthis.batteryOcv = parseBatteryOcv(data[1]);\n"
    "\t\tthis.batterySpec = parseBatterySpec(data[1]);\n"
    "\t\tthis.usableMah = this.batterySpec && this.batterySpec.usable_mah != null ? +this.batterySpec.usable_mah : 3000;\n"
)
LUCI_ALGO_DIV_BEFORE = "\t\tthis.bo = E('div', { style: 'margin:-.4em 0 1em' });\n"
LUCI_ALGO_DIV_AFTER = "\t\tthis.bo = E('div', { style: 'margin:-.4em 0 1em' });\n\t\tthis.algo = E('div', { style: 'margin:-.4em 0 1em' });\n"
LUCI_ALGO_ARRAY_BEFORE = "\t\t\tthis.now,\n\t\t\tthis.cc,\n\t\t\tthis.bo,\n"
LUCI_ALGO_ARRAY_AFTER = "\t\t\tthis.now,\n\t\t\tthis.cc,\n\t\t\tthis.bo,\n\t\t\tthis.algo,\n"
LUCI_OCV_METHOD_BEFORE = LUCI_BO_METHOD
LUCI_OCV_METHOD_AFTER = (
    "\trenderBatteryOcv: function(x) { // e5-bat-ocv + e5-alg-v2\n"
    "\t\tif (!this.bo) return;\n"
    "\t\tconst b = this.batteryOcv;\n"
    "\t\tif (!b || b.ocv_mv == null) { this.bo.textContent = ''; return; }\n"
    "\t\tthis.bo.textContent = '真实电量（OCV）：OCV ' + (b.ocv_mv / 1000).toFixed(2) + ' V (~' + b.ocv_pct + '%) · '\n"
    "\t\t\t+ (b.stopped == 1 ? '已停充(' + (b.reason || 'unknown') + ')' : '充电中')\n"
    "\t\t\t+ (b.stop_ocv_mv ? ' · 停充阈值 ' + (b.stop_ocv_mv / 1000).toFixed(2) + ' V' : '')\n"
    "\t\t\t+ (b.temp_warn ? ' · 低温偏差（' + (b.temp_c != null ? b.temp_c + '°C' : '<20°C') + '）' : '');\n"
    "\t},\n"
    "\n"
    "\trenderBatterySpec: function(x) { // e5-alg-v2\n"
    "\t\tif (!this.algo) return;\n"
    "\t\tconst sp = this.batterySpec;\n"
    "\t\tif (!sp) { this.algo.textContent = ''; return; }\n"
    "\t\tlet text = '电池规格：额定 ' + sp.rated_mah + ' mAh / ' + sp.rated_wh + ' Wh（' + sp.nominal_v + ' V）· 可用 ' + sp.usable_mah + ' mAh'\n"
    "\t\t\t+ (sp.calib_segments != null ? '（' + sp.calib_segments + ' 段长拔线校准）' : '')\n"
    "\t\t\t+ (sp.usable_wh != null ? ' / ' + sp.usable_wh + ' Wh' : '')\n"
    "\t\t\t+ (sp.design_mah != null ? ' · 设计 ' + sp.design_mah + ' mAh' : '')\n"
    "\t\t\t+ (sp.full_days != null ? ' · 满电约 ' + sp.full_days + ' 天' : '')\n"
    "\t\t\t+ (sp.window_80_20_days != null ? ' · 80→20% 约 ' + sp.window_80_20_days + ' 天' : '');\n"
    "\t\tconst b = this.batteryOcv;\n"
    "\t\tlet soc = null, src = '';\n"
    "\t\tif (b && b.ocv_pct != null) { soc = +b.ocv_pct; src = 'OCV'; }\n"
    "\t\telse if (x && x.fgu != null) { soc = x.fgu / 10; src = 'FGU'; }\n"
    "\t\tif (soc != null) {\n"
    "\t\t\ttext += ' · SOC ' + (+soc).toFixed(1) + '%（' + src + '）';\n"
    "\t\t\tif (x && x.plugged && kind(x) == 'charging') {\n"
    "\t\t\t\tconst recent = this.samples.filter((y) => y.t > x.t - 300 && y.plugged && kind(y) == 'charging');\n"
    "\t\t\t\tconst avgma = recent.length ? recent.reduce((a, y) => a + y.ma, 0) / recent.length : x.ma;\n"
    "\t\t\t\tif (avgma > 0) {\n"
    "\t\t\t\t\tconst cap = +sp.usable_mah;\n"
    "\t\t\t\t\tif (soc < 100) text += ' · 预计充满约 ' + Math.round((100 - soc) / 100 * cap / avgma * 60) + ' 分钟';\n"
    "\t\t\t\t\tif (soc < 80) text += ' · 距80%停充约 ' + Math.round((80 - soc) / 100 * cap / avgma * 60) + ' 分钟';\n"
    "\t\t\t\t\telse text += ' · 已达80%停充区间';\n"
    "\t\t\t\t}\n"
    "\t\t\t}\n"
    "\t\t}\n"
    "\t\tthis.algo.textContent = text;\n"
    "\t},\n"
    "\n"
)
LUCI_RATE_BEFORE = (
    "\t\t\tconst pct = c.a.battery != null && c.b.battery != null ? c.a.battery + '% → ' + c.b.battery + '%' : '—';\n"
    "\t\t\tconst rate = c.a.battery != null && c.b.battery != null && span >= 600\n"
    "\t\t\t\t? ((c.b.battery - c.a.battery) * 3600 / span).toFixed(1) + '% / 小时' : '—';\n"
)
LUCI_RATE_AFTER = (
    "\t\t\tconst pct = c.a.battery != null && c.b.battery != null ? '系统显示 ' + c.a.battery + '% → ' + c.b.battery + '%' : '—';\n"
    "\t\t\tconst rate = c.a.fgu != null && c.b.fgu != null && span >= 600\n"
    "\t\t\t\t? (((c.b.fgu - c.a.fgu) / 10) * 3600 / span).toFixed(1) + '% / 小时'\n"
    "\t\t\t\t: (c.a.battery != null && c.b.battery != null && span >= 600\n"
    "\t\t\t\t\t? ((c.b.battery - c.a.battery) * 3600 / span).toFixed(1) + '% / 小时' : '—');\n"
)
LUCI_DESC_BEFORE = (
    "\t\t\tE('div', { 'class': 'cbi-value-description' }, (this.designMah ?\n"
    "\t\t\t\t'“满电可用”按电池设计容量 ' + this.designMah + ' mAh ÷ 平均电流估算，未计电池老化和低电量截止。' :\n"
    "\t\t\t\t'读不到电池容量，不估算续航。') +\n"
    "\t\t\t\t'深度休眠的时长是挂起的实际时长，耗电 = 电量计在休眠前后的差（0.1% 一档，约 ' +\n"
    "\t\t\t\t(this.designMah ? Math.round(this.designMah / 1000) : 3) + ' mAh）× 电压：' +\n"
    "\t\t\t\t'休眠累计不到 10 分钟时显示“待测”，越长越准；“范围”只列出 30 分钟以上的单次休眠。'),\n"
)
LUCI_DESC_AFTER = (
    "\t\t\tE('div', { 'class': 'cbi-value-description' }, (this.usableMah ?\n"
    "\t\t\t\t'“满电可用”按后端校准可用容量 ' + this.usableMah + ' mAh（额定 ' + (this.batterySpec && this.batterySpec.rated_mah != null ? this.batterySpec.rated_mah : 3000) + ' mAh / ' + (this.batterySpec && this.batterySpec.rated_wh != null ? this.batterySpec.rated_wh : 11.4) + ' Wh' + (this.batterySpec && this.batterySpec.calib_segments != null ? '，' + this.batterySpec.calib_segments + ' 段长拔线校准' : '') + '）÷ 平均电流估算，未计电池老化和低电量截止；满电约 ' + (this.batterySpec && this.batterySpec.full_days != null ? this.batterySpec.full_days + ' 天' : '—') + '，80→20% 约 ' + (this.batterySpec && this.batterySpec.window_80_20_days != null ? this.batterySpec.window_80_20_days + ' 天' : '—') + '。' :\n"
    "\t\t\t\t'读不到电池容量，不估算续航。') +\n"
    "\t\t\t\t'深度休眠的时长是挂起的实际时长，耗电 = 电量计在休眠前后的差（0.1% 一档，约 ' +\n"
    "\t\t\t\t(this.usableMah ? (this.usableMah / 1000).toFixed(2) : '3') + ' mAh）× 电压：' +\n"
    "\t\t\t\t'休眠累计不到 10 分钟时显示“待测”，越长越准；“范围”只列出 30 分钟以上的单次休眠。'),\n"
)

# ---- e5-volt-unit: human-readable voltage in V; JSON fields stay *_mv ----
CARD_V_OCV_OLD = "OCV ${bo.ocv_mv} mV (~${bo.ocv_pct}%)"
CARD_V_OCV_NEW = "OCV ${(bo.ocv_mv / 1000).toFixed(2)} V (~${bo.ocv_pct}%)"
CARD_V_STOP_OLD = "+ bo.stop_ocv_mv + ' mV'"
CARD_V_STOP_NEW = "+ (bo.stop_ocv_mv / 1000).toFixed(2) + ' V'"
LUCI_V_AVG_OLD = "+ ' · 均压 ' + c.v_avg_mv + ' mV（'"
LUCI_V_AVG_NEW = "+ ' · 均压 ' + (c.v_avg_mv / 1000).toFixed(2) + ' V（'"
LUCI_V_OCV_OLD = "'真实电量（OCV）：OCV ' + b.ocv_mv + ' mV (~' + b.ocv_pct + '%) · '"
LUCI_V_OCV_NEW = "'真实电量（OCV）：OCV ' + (b.ocv_mv / 1000).toFixed(2) + ' V (~' + b.ocv_pct + '%) · '"
LUCI_V_STOP_OLD = "+ (b.stop_ocv_mv ? ' · 停充阈值 ' + b.stop_ocv_mv + ' mV' : '')"
LUCI_V_STOP_NEW = "+ (b.stop_ocv_mv ? ' · 停充阈值 ' + (b.stop_ocv_mv / 1000).toFixed(2) + ' V' : '')"


def upgrade_volt(s, pairs, name):
    for old, new in pairs:
        n = s.count(old)
        if n:
            if n != 1:
                raise ValueError("%s 电压升级锚点命中 %d 次（应为 1）" % (name, n))
            s = s.replace(old, new, 1)
    return s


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
    mode = os.stat(path).st_mode
    tmp = path + ".e5new"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(tmp, mode & 0o777)
    os.replace(tmp, path)


def rep(s, name, before, after, expected=1):
    got = s.count(before)
    if got != expected:
        raise ValueError("锚点 %s 命中 %d 次（应为 %d）" % (name, got, expected))
    return s.replace(before, after, expected if expected == 1 else got)


def patch_backend():
    if not os.path.exists(BACKEND):
        print("backend.uc: 不存在，跳过")
        return
    s = read(BACKEND)
    t = s
    had_alg = MARK_ALG in s
    had_w2 = MARK_W2 in s
    if not had_alg:
        if MARK_OCV not in t:
            if MARK not in t:
                t = rep(t, "backend.status", BACKEND_ANCHOR, BACKEND_FN + BACKEND_ANCHOR)
                t = rep(t, "backend.return", BACKEND_RET_BEFORE, BACKEND_RET_AFTER)
            t = rep(t, "backend.ocv_fn", BACKEND_ANCHOR, BACKEND_OCV_FN + BACKEND_ANCHOR)
            t = rep(t, "backend.ocv_ret", BACKEND_RET_OCV_BEFORE, BACKEND_RET_OCV_AFTER)
        t = rep(t, "backend.ocv_relocate", BACKEND_OCV_FN + BACKEND_ANCHOR, BACKEND_ANCHOR)
        t = rep(t, "backend.spec_fn", BACKEND_SPEC_ANCHOR, BACKEND_EARLY_FNS + BACKEND_SPEC_ANCHOR)
        t = rep(t, "backend.cap", BACKEND_CAP_BEFORE, BACKEND_CAP_AFTER)
        t = rep(t, "backend.session_r", BACKEND_SESSION_R_BEFORE, BACKEND_SESSION_R_AFTER)
        t = rep(t, "backend.pct", BACKEND_PCT_BEFORE, BACKEND_PCT_AFTER)
        t = rep(t, "backend.full", BACKEND_FULL_BEFORE, BACKEND_FULL_AFTER)
        t = rep(t, "backend.ret_alg", BACKEND_RET_ALG_BEFORE, BACKEND_RET_ALG_AFTER)
        if (MARK not in t or MARK_OCV not in t or MARK_ALG not in t
                or "battery_ocv: battery_ocv()" not in t
                or "battery_spec: battery_spec()" not in t
                or "stop80_minutes" not in t or "soc_source" not in t):
            raise ValueError("backend 注入校验失败")
    if not had_w2:
        # e5-w2-unified-v1: 兼容平滑升级（W1 plugins-sync 前后文本均可锚定）
        t = rep(t, "backend.w2.run", BACKEND_W2_RUN_BEFORE, BACKEND_W2_RUN_AFTER)
        t = rep(t, "backend.w2.init", BACKEND_W2_INIT_BEFORE, BACKEND_W2_INIT_AFTER)
        t = rep(t, "backend.w2.else_start", BACKEND_W2_ELSE_START_BEFORE,
                BACKEND_W2_ELSE_START_AFTER)
        t = rep(t, "backend.w2.else_restart", BACKEND_W2_ELSE_RESTART_BEFORE,
                BACKEND_W2_ELSE_RESTART_AFTER)
        if (MARK_W2 not in t or "unified_owner()" not in t
                or "unified_alive()" not in t
                or BACKEND_W2_ELSE_START_AFTER not in t
                or BACKEND_W2_ELSE_RESTART_AFTER not in t):
            raise ValueError("backend W2 注入校验失败")
    else:
        missing = [name for name, frag in (
            ("w2.run", BACKEND_W2_RUN_AFTER),
            ("w2.init", BACKEND_W2_INIT_AFTER),
            ("w2.else_start", BACKEND_W2_ELSE_START_AFTER),
            ("w2.else_restart", BACKEND_W2_ELSE_RESTART_AFTER),
        ) if frag not in t]
        if missing:
            raise ValueError("backend W2 标记存在但内容不完整: %s" % ",".join(missing))
    if t == s:
        if had_w2:
            print("backend.uc: 已打过 e5-w2-unified-v1，跳过")
        else:
            print("backend.uc: 已打过 e5-alg-v2，跳过")
        return
    backup(BACKEND)
    write(BACKEND, t)
    if had_alg:
        print("backend.uc: 已升级 e5-w2-unified-v1（统一采样器 running/ensure_installed 适配）")
    else:
        print("backend.uc: 已补（cc_range + OCV + e5-alg-v2 usable/SOC 预测 + e5-w2-unified-v1）")


def patch_card():
    if not os.path.exists(CARD):
        print("powermon-card.js: 不存在，跳过")
        return
    s = read(CARD)
    t = s
    if MARK_ALG in s:
        print("powermon-card.js: 已打过 e5-alg-v2，检查电压单位升级")
    else:
        if MARK_OCV not in t:
            if MARK not in t:
                t = rep(t, "card.now", CARD_BEFORE, CARD_AFTER)
            t = rep(t, "card.ocv", CARD_AFTER, CARD_OCV_AFTER)
        t = rep(t, "card.v", CARD_V_BEFORE, CARD_V_AFTER)
        t = rep(t, "card.bo", CARD_BO_BEFORE, CARD_BO_AFTER)
        t = rep(t, "card.html", CARD_HTML_BEFORE, CARD_HTML_AFTER)
        t = rep(t, "card.bat_row", CARD_BAT_ROW_BEFORE, CARD_BAT_ROW_AFTER)
        t = rep(t, "card.full_row", CARD_FULL_ROW_BEFORE, CARD_FULL_ROW_AFTER)
        if (MARK not in t or MARK_OCV not in t or MARK_ALG not in t
                or "boLine" not in t or "st.cc_range" not in t
                or "battery_spec" not in t or "stop80_minutes" not in t
                or "temp_warn" not in t or "系统显示" not in t):
            raise ValueError("card 注入校验失败")
    t = upgrade_volt(t, ((CARD_V_OCV_OLD, CARD_V_OCV_NEW),
                         (CARD_V_STOP_OLD, CARD_V_STOP_NEW)), "powermon-card.js")
    if CARD_V_OCV_NEW not in t or CARD_V_STOP_NEW not in t:
        raise ValueError("card 电压 V 展示注入校验失败")
    if "mV" in t:
        raise ValueError("powermon-card.js 仍残留 mV 文案")
    if t == s:
        print("powermon-card.js: 电压已是 V 展示，跳过")
        return
    backup(CARD)
    write(CARD, t)
    if MARK_ALG in s:
        print("powermon-card.js: 已升级为 V 电压展示（兼容 e5-alg-v2 幂等升级）")
    else:
        print("powermon-card.js: 已补（cc_range + OCV + e5-alg-v2 规格/天数/预测 + V 展示）")


def patch_luci(path):
    if not os.path.exists(path):
        print("%s: 不存在，跳过" % path)
        return None
    if os.path.islink(path):
        real = os.path.realpath(path)
        src_real = os.path.realpath(LUCI_SRC)
        if real == src_real:
            print("%s: 已是单一真源软链 -> %s，跳过" % (path, real))
            return None
        raise ValueError("%s 是软链但未指向单一真源 %s（实际 -> %s）" % (path, src_real, real))
    s = read(path)
    if MARK_ALG in s:
        print("%s: 已打过 e5-alg-v2，检查电压单位升级" % path)
        t = upgrade_volt(s, ((LUCI_V_AVG_OLD, LUCI_V_AVG_NEW),
                             (LUCI_V_OCV_OLD, LUCI_V_OCV_NEW),
                             (LUCI_V_STOP_OLD, LUCI_V_STOP_NEW)), path)
        if (LUCI_V_AVG_NEW not in t or LUCI_V_OCV_NEW not in t
                or LUCI_V_STOP_NEW not in t):
            raise ValueError("%s 电压 V 展示注入校验失败" % path)
        if "mV" in t:
            raise ValueError("%s 仍残留 mV 文案" % path)
        if t == s:
            print("%s: 电压已是 V 展示，跳过" % path)
            return s
        backup(path)
        write(path, t)
        print("%s: 已升级为 V 电压展示（兼容 e5-alg-v2 幂等升级）" % path)
        return t
    t = s
    if MARK_OCV not in t:
        if MARK not in t:
            t = rep(t, "luci.csv", LUCI_CSV_BEFORE, LUCI_CSV_AFTER)
            t = rep(t, "luci.kind", LUCI_KIND_BEFORE, LUCI_PARSE_SUMMARY + LUCI_KIND_BEFORE)
            t = rep(t, "luci.design", LUCI_DESIGN_BEFORE, LUCI_DESIGN_AFTER)
            t = rep(t, "luci.load", LUCI_LOAD_BEFORE, LUCI_LOAD_AFTER)
            t = rep(t, "luci.render", LUCI_RENDER_BEFORE, LUCI_RENDER_AFTER)
            t = rep(t, "luci.now", LUCI_NOW_BEFORE, LUCI_NOW_AFTER)
            t = rep(t, "luci.array", LUCI_ARRAY_BEFORE, LUCI_ARRAY_AFTER)
            t = rep(t, "luci.now_end", LUCI_NOW_END_BEFORE, LUCI_NOW_END_AFTER)
            # refresh 之前插入 renderCC（先把 renderCC 插好，再替换 refresh 块）
            t = rep(t, "luci.refresh_anchor", "\trefresh: function() {\n",
                    LUCI_CC_METHOD + "\trefresh: function() {\n")
            t = rep(t, "luci.refresh", LUCI_REFRESH_BEFORE, LUCI_REFRESH_AFTER)
        t = rep(t, "luci.parse_battery", LUCI_KIND_BEFORE, LUCI_PARSE_BATTERY + LUCI_KIND_BEFORE)
        t = rep(t, "luci.bo_prop", LUCI_BO_PROP_BEFORE, LUCI_BO_PROP_AFTER)
        t = rep(t, "luci.bo_render", LUCI_BO_RENDER_BEFORE, LUCI_BO_RENDER_AFTER)
        t = rep(t, "luci.bo_now", LUCI_BO_NOW_BEFORE, LUCI_BO_NOW_AFTER)
        t = rep(t, "luci.bo_array", LUCI_BO_ARRAY_BEFORE, LUCI_BO_ARRAY_AFTER)
        t = rep(t, "luci.bo_now_end", LUCI_BO_NOW_END_BEFORE, LUCI_BO_NOW_END_AFTER)
        t = rep(t, "luci.bo_method", "\trefresh: function() {\n",
                LUCI_BO_METHOD + "\trefresh: function() {\n")
        t = rep(t, "luci.bo_refresh", LUCI_BO_REFRESH_BEFORE, LUCI_BO_REFRESH_AFTER)
    # e5-alg-v2
    t = rep(t, "luci.parse_spec", LUCI_KIND_BEFORE, LUCI_PARSE_SPEC + LUCI_KIND_BEFORE)
    t = rep(t, "luci.props", LUCI_PROPS_BEFORE, LUCI_PROPS_AFTER)
    t = rep(t, "luci.load_alg", LUCI_LOAD_ALG_BEFORE, LUCI_LOAD_ALG_AFTER)
    t = rep(t, "luci.hover", LUCI_HOVER_BEFORE, LUCI_HOVER_AFTER)
    t = rep(t, "luci.sleeps", LUCI_SLEEPS_BEFORE, LUCI_SLEEPS_AFTER)
    t = rep(t, "luci.sleeps_chart", LUCI_SLEEPS_CHART_BEFORE, LUCI_SLEEPS_CHART_AFTER)
    t = rep(t, "luci.life", LUCI_LIFE_BEFORE, LUCI_LIFE_AFTER)
    t = rep(t, "luci.now_bat", LUCI_NOW_BAT_BEFORE, LUCI_NOW_BAT_AFTER)
    t = rep(t, "luci.now_call", LUCI_NOW_CALL_BEFORE, LUCI_NOW_CALL_AFTER)
    t = rep(t, "luci.refresh_alg", LUCI_REFRESH_ALG_BEFORE, LUCI_REFRESH_ALG_AFTER)
    t = rep(t, "luci.render_alg", LUCI_RENDER_ALG_BEFORE, LUCI_RENDER_ALG_AFTER)
    t = rep(t, "luci.algo_div", LUCI_ALGO_DIV_BEFORE, LUCI_ALGO_DIV_AFTER)
    t = rep(t, "luci.algo_array", LUCI_ALGO_ARRAY_BEFORE, LUCI_ALGO_ARRAY_AFTER)
    t = rep(t, "luci.ocv_method", LUCI_OCV_METHOD_BEFORE, LUCI_OCV_METHOD_AFTER)
    t = rep(t, "luci.rate", LUCI_RATE_BEFORE, LUCI_RATE_AFTER)
    t = rep(t, "luci.desc", LUCI_DESC_BEFORE, LUCI_DESC_AFTER)
    if (MARK not in t or MARK_OCV not in t or MARK_ALG not in t
            or "this.batteryOcv" not in t or "renderBatteryOcv" not in t
            or "renderBatterySpec" not in t or "batterySpec" not in t
            or "designMah" in t or "charge_full_design" in t or "charge_full" in t):
        raise ValueError("luci 注入校验失败")
    t = upgrade_volt(t, ((LUCI_V_AVG_OLD, LUCI_V_AVG_NEW),
                         (LUCI_V_OCV_OLD, LUCI_V_OCV_NEW),
                         (LUCI_V_STOP_OLD, LUCI_V_STOP_NEW)), path)
    if (LUCI_V_AVG_NEW not in t or LUCI_V_OCV_NEW not in t
            or LUCI_V_STOP_NEW not in t):
        raise ValueError("%s 电压 V 展示注入校验失败" % path)
    if "mV" in t:
        raise ValueError("%s 仍残留 mV 文案" % path)
    backup(path)
    write(path, t)
    print("%s: 已补（cc_range + OCV + e5-alg-v2 规格/预测/系统显示标注 + V 展示）" % path)
    return t


def revert():
    w2_src = os.path.join(W2_BACKUP, BACKEND.lstrip("/"))
    if os.path.exists(w2_src) and not FULL_REVERT:
        # Wave 2 只改 backend.uc（其余目标件 W2 未动）；还原到 W2 前备份。
        # 完整事务回滚（含 e5-powersam / healthcheck / 服务状态）用 W2 restore.sh。
        shutil.copy2(w2_src, BACKEND)
        print("恢复 %s（/root/e5-backup/webopt-w2-20261229 备份）" % BACKEND)
        print("Wave 2 已回退到 W1 状态；完整回滚请执行 /root/e5-backup/webopt-w2-20261229/restore.sh")
        return
    for path in TARGETS:
        if os.path.islink(path):
            print("%s: 单一真源软链，跳过恢复（由源件负责还原）" % path)
            continue
        src = os.path.join(BACKUP, path.lstrip("/"))
        if os.path.exists(src):
            shutil.copy2(src, path)
            print("恢复 %s" % path)
        else:
            print("没有备份，跳过 %s" % path)


if REVERT:
    revert()
else:
    for fn in (patch_backend, patch_card, lambda: patch_luci(LUCI_SRC), lambda: patch_luci(LUCI_DST)):
        try:
            fn()
        except Exception as e:
            print("patch-powermon: 出错，跳过（%s）" % (e,))
