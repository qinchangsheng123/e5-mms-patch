#!/usr/bin/env python3
"""e5-charge OCV 双保险停充补丁（步骤 2 + alg123 四舍五入对齐）。

在设备上跑（root）：

    python3 /etc/e5/mms/patch-charge.py            # 打补丁，已打过就跳过
    python3 /etc/e5/mms/patch-charge.py --revert   # 用步骤 2 备份恢复

e5-charge-ocv-round-v2：read_ocv_mv() 使用 $(((v + 500) / 1000)) 四舍五入，
与 e5-powersam/e5-healthcheck 的 Python round() 对齐；兼容从旧 v1 补丁平滑升级，
stop_ocv_mv=4053 / start_ocv_mv=3585 保持不变。

改动内容（锚点替换，失败不写半成品）：
  * 读取 /sys/class/power_supply/sc27xx-fgu/voltage_ocv（有效区间 3000..4500 mV）
    和 UCI `e5-charge.main.stop_ocv_mv`（默认 4053 mV=80%）/`start_ocv_mv`
    （默认 3585 mV=20%）；参数设为 0 可关闭对应 OCV 判断。
  * 保留原有 block / full_once=1 优先逻辑。
  * 停充（want=1）：cap >= stop 或（stop_ocv_mv>0 且有效 OCV >= stop_ocv_mv
    连续 2 轮）触发；原因写 /tmp/run/e5-charge/reason（cap / ocv）。
  * 恢复（want=0）：cap <= start 且无有效高 OCV（OCV 无效或 < stop_ocv_mv-100），
    或 start_ocv_mv>0 且有效 OCV <= start_ocv_mv 连续 2 轮；其余保持 stopped。
"""
import os
import re
import shutil
import sys

MARK = "e5-charge-ocv-guard-v1"
MARK_V2 = "e5-charge-ocv-round-v2"
TARGET = "/usr/libexec/e5-charge"
BACKUP = "/root/e5-backup/step2-20261227/usr/libexec/e5-charge"
REVERT = "--revert" in sys.argv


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


def backup():
    if os.path.exists(BACKUP):
        return
    os.makedirs(os.path.dirname(BACKUP), exist_ok=True)
    shutil.copy2(TARGET, BACKUP)


def rep_once(s, pattern, repl, name):
    new, n = re.subn(pattern, repl, s, count=1)
    if n != 1:
        raise ValueError("锚点 %s 命中 %d 次（应为 1）" % (name, n))
    return new

def patch():
    if not os.path.exists(TARGET):
        raise ValueError("找不到 %s" % TARGET)
    s = read(TARGET)
    if MARK_V2 in s:
        print("e5-charge: 已打过 e5-charge-ocv-round-v2，跳过")
        return
    if MARK in s:
        # 兼容旧 v1 补丁平滑升级：只改 read_ocv_mv 取整与版本注释
        t = rep_once(
            s,
            r'(?m)^# e5-charge-ocv-guard-v1: DTB OCV 双保险停充（4053 mV=80%，3585 mV=20%；设为 0 关闭）\n',
            lambda m: (
                m.group(0)
                + "# e5-charge-ocv-round-v2: read_ocv_mv 四舍五入（(v+500)/1000）对齐 Python round()\n"
            ),
            "v2_header",
        )
        t = rep_once(
            t,
            r'(?m)^(\s*)echo \$\(\(v / 1000\)\)\n',
            lambda m: m.group(1) + "echo $(((v + 500) / 1000))\n",
            "v2_round",
        )
        if MARK not in t or MARK_V2 not in t or "echo $(((v + 500) / 1000))" not in t:
            raise ValueError("v2 升级校验失败")
        backup()
        write(TARGET, t)
        print("e5-charge: 已从 v1 平滑升级（read_ocv_mv 四舍五入）")
        return

    t = rep_once(
        s,
        r"(?m)^BAT=/sys/class/power_supply/battery\n",
        lambda m: (
            "# e5-charge-ocv-guard-v1: DTB OCV 双保险停充（4053 mV=80%，3585 mV=20%；设为 0 关闭）\n"
            "# e5-charge-ocv-round-v2: read_ocv_mv 四舍五入（(v+500)/1000）对齐 Python round()\n"
            "#   stop_ocv_mv   OCV 停充阈值（mV，默认 4053）\n"
            "#   start_ocv_mv  OCV 恢复阈值（mV，默认 3585）\n"
            + m.group(0)
        ),
        "BAT",
    )
    t = rep_once(
        t,
        r'(?m)^HIZ=/sys/class/power_supply/aw322xx_charger/high_impedance_enable\n',
        lambda m: m.group(0) + "OCV=/sys/class/power_supply/sc27xx-fgu/voltage_ocv\n",
        "HIZ",
    )
    t = rep_once(
        t,
        r'(?m)^hiz\(\) \{ cat "\$HIZ" 2>/dev/null \|\| echo 0; \}\n',
        lambda m: m.group(0) + (
            "\n"
            "# 有效 OCV 输出毫伏；缺失/非数字/超出 3000..4500 mV 返回 1\n"
            "read_ocv_mv() {\n"
            "\tv=$(cat \"$OCV\" 2>/dev/null || true)\n"
            "\tcase \"$v\" in\n"
            "\t\t''|*[!0-9]*) return 1 ;;\n"
            "\tesac\n"
            "\t[ \"$v\" -ge 3000000 ] 2>/dev/null || return 1\n"
            "\t[ \"$v\" -le 4500000 ] 2>/dev/null || return 1\n"
            "\techo $(((v + 500) / 1000))\n"
            "}\n"
        ),
        "hiz",
    )
    t = rep_once(
        t,
        r'(?m)^rm -f "\$STATE/stopped"\nstopped=0\nwhile :; do\n',
        lambda m: (
            'rm -f "$STATE/stopped" "$STATE/reason"\n'
            "stopped=0\n"
            "ocv_stop_cnt=0\n"
            "ocv_resume_cnt=0\n"
            "while :; do\n"
        ),
        "startup",
    )
    t = rep_once(
        t,
        (
            r'(?m)^([ \t]*)cap=\$\(cat "\$BAT/capacity" 2>/dev/null \|\| echo 0\)\n'
            r"\1enabled=\$\(cfg enabled 0\); stop=\$\(cfg stop 80\); start=\$\(cfg start 70\)\n"
            r"\1full_once=\$\(cfg full_once 0\)\n"
        ),
        lambda m: (
            (m.group(1) + 'cap=$(cat "$BAT/capacity" 2>/dev/null || echo 0)\n')
            + (m.group(1) + "enabled=$(cfg enabled 0); stop=$(cfg stop 80); start=$(cfg start 70)\n")
            + (m.group(1) + "full_once=$(cfg full_once 0)\n")
            + (m.group(1) + "stop_ocv_mv=$(cfg stop_ocv_mv 4053); start_ocv_mv=$(cfg start_ocv_mv 3585)\n")
            + (m.group(1) + "case \"$stop_ocv_mv\" in ''|*[!0-9]*) stop_ocv_mv=4053 ;; esac\n")
            + (m.group(1) + "case \"$start_ocv_mv\" in ''|*[!0-9]*) start_ocv_mv=3585 ;; esac\n")
            + (m.group(1) + "ocv_val=$(read_ocv_mv 2>/dev/null || true)\n")
            + (m.group(1) + "ocv_stop_cond=0; ocv_resume_cond=0; high_ocv=0\n")
            + (m.group(1) + "if [ -n \"$ocv_val\" ]; then\n")
            + (m.group(1) + "\tif [ \"$stop_ocv_mv\" -gt 0 ] && [ \"$ocv_val\" -ge \"$stop_ocv_mv\" ]; then\n")
            + (m.group(1) + "\t\tocv_stop_cond=1\n")
            + (m.group(1) + "\tfi\n")
            + (m.group(1) + "\tif [ \"$stop_ocv_mv\" -gt 0 ] && [ \"$ocv_val\" -ge $((stop_ocv_mv - 100)) ]; then\n")
            + (m.group(1) + "\t\thigh_ocv=1\n")
            + (m.group(1) + "\tfi\n")
            + (m.group(1) + "\tif [ \"$start_ocv_mv\" -gt 0 ] && [ \"$ocv_val\" -le \"$start_ocv_mv\" ]; then\n")
            + (m.group(1) + "\t\tocv_resume_cond=1\n")
            + (m.group(1) + "\tfi\n")
            + (m.group(1) + "fi\n")
            + (m.group(1) + "if [ \"$ocv_stop_cond\" = 1 ]; then ocv_stop_cnt=$((ocv_stop_cnt + 1)); else ocv_stop_cnt=0; fi\n")
            + (m.group(1) + "if [ \"$ocv_resume_cond\" = 1 ]; then ocv_resume_cnt=$((ocv_resume_cnt + 1)); else ocv_resume_cnt=0; fi\n")
        ),
        "loop_read",
    )
    t = rep_once(
        t,
        (
            r'(?ms)^([ \t]*)if \[ "\$\(cfg block 0\)" = 1 \]; then\n'
            r".*?^\1fi\n"
        ),
        lambda m: (
            m.group(1) + 'reason=""\n'
            + m.group(1) + 'if [ "$(cfg block 0)" = 1 ]; then\n'
            + m.group(1) + "\twant=1          # (held off: the battery runs the device)\n"
            + m.group(1) + "\treason=block\n"
            + m.group(1) + 'elif [ "$full_once" = 1 ]; then\n'
            + m.group(1) + "\twant=0\n"
            + m.group(1) + '\tif [ "$cap" -ge 100 ] || [ "$(cat $BAT/status)" = Full ]; then\n'
            + m.group(1) + "\t\tuci set e5-charge.main.full_once=0 && uci commit e5-charge\n"
            + m.group(1) + '\t\tlogger -t e5-charge "full once: reached $cap %, back to the limit"\n'
            + m.group(1) + "\tfi\n"
            + m.group(1) + 'elif [ "$enabled" != 1 ]; then\n'
            + m.group(1) + "\twant=0\n"
            + m.group(1) + 'elif [ "$cap" -ge "$stop" ]; then\n'
            + m.group(1) + "\twant=1\n"
            + m.group(1) + "\treason=cap\n"
            + m.group(1) + 'elif [ "$ocv_stop_cnt" -ge 2 ]; then\n'
            + m.group(1) + "\twant=1\n"
            + m.group(1) + "\treason=ocv\n"
            + m.group(1) + 'elif [ "$cap" -le "$start" ] && [ "$high_ocv" = 0 ]; then\n'
            + m.group(1) + "\twant=0\n"
            + m.group(1) + 'elif [ "$ocv_resume_cnt" -ge 2 ]; then\n'
            + m.group(1) + "\twant=0\n"
            + m.group(1) + "else\n"
            + m.group(1) + "\twant=$stopped          # between the two: keep what it does\n"
            + m.group(1) + "fi\n"
        ),
        "policy",
    )
    t = rep_once(
        t,
        (
            r'(?ms)^([ \t]*)if online && \{ \[ "\$want" != "\$stopped" \] \|\| \[ ! -f "\$STATE/stopped" \] \|\|\n'
            r'.*?^\1! online && \[ "\$stopped" = 1 \] && \{ stopped=0; rm -f "\$STATE/stopped"; \}\n'
        ),
        lambda m: (
            m.group(1) + 'if online && { [ "$want" != "$stopped" ] || [ ! -f "$STATE/stopped" ] ||\n'
            + m.group(1) + '               { [ "$want" = 1 ] && [ "$(hiz)" != 1 ]; }; }; then\n'
            + m.group(1) + '\tif set_stop "$want"; then\n'
            + m.group(1) + '\t\tif [ "$want" = 1 ]; then\n'
            + m.group(1) + '\t\t\tif [ -n "$reason" ]; then\n'
            + m.group(1) + '\t\t\t\tprintf \'%s\\n\' "$reason" > "$STATE/reason"\n'
            + m.group(1) + '\t\t\telif [ ! -f "$STATE/reason" ]; then\n'
            + m.group(1) + '\t\t\t\tprintf \'cap\\n\' > "$STATE/reason"\n'
            + m.group(1) + "\t\t\tfi\n"
            + m.group(1) + "\t\telse\n"
            + m.group(1) + '\t\t\trm -f "$STATE/reason"\n'
            + m.group(1) + "\t\tfi\n"
            + m.group(1) + '\t\t[ "$want" != "$stopped" ] &&\n'
            + m.group(1) + '\t\t\tlogger -t e5-charge "$( [ "$want" = 1 ] && echo stop || echo resume ) charging at $cap % (reason=${reason:-none})"\n'
            + m.group(1) + "\t\tstopped=$want\n"
            + m.group(1) + "\tfi\n"
            + m.group(1) + "fi\n"
            + m.group(1) + '! online && [ "$stopped" = 1 ] && { stopped=0; rm -f "$STATE/stopped" "$STATE/reason"; }\n'
        ),
        "online",
    )

    for needle in (
        MARK,
        MARK_V2,
        "echo $(((v + 500) / 1000))",
        "OCV=/sys/class/power_supply/sc27xx-fgu/voltage_ocv",
        "stop_ocv_mv",
        "ocv_stop_cnt",
        "ocv_resume_cnt",
        "$STATE/reason",
        "reason=ocv",
    ):
        if needle not in t:
            raise ValueError("注入校验失败：缺少 %s" % needle)
    backup()
    write(TARGET, t)
    print("e5-charge: 已补（OCV 双保险停充 + v2 四舍五入）")


def revert():
    if os.path.exists(BACKUP):
        shutil.copy2(BACKUP, TARGET)
        print("恢复 %s" % TARGET)
    else:
        print("没有备份，跳过 %s" % TARGET)


if REVERT:
    revert()
else:
    try:
        patch()
    except Exception as e:
        print("patch-charge: 出错，跳过（%s）" % e)
        sys.exit(1)
