#!/bin/sh
# 打成可分发 tar.gz：sh package.sh
set -eu
VERSION=$(cat VERSION)
NAME=e5-mms-patch-$VERSION
OUT=dist

rm -rf "$OUT/$NAME" "$OUT/$NAME.tar.gz" "$OUT/$NAME.tar.gz.sha256"
mkdir -p "$OUT/$NAME"

for f in install.sh uninstall.sh README.md CHANGELOG.md LICENSE VERSION; do
	cp "$f" "$OUT/$NAME/"
done
cp -r files "$OUT/$NAME/"

chmod 755 "$OUT/$NAME/install.sh" "$OUT/$NAME/uninstall.sh"
chmod 755 "$OUT/$NAME/files/"*.sh "$OUT/$NAME/files/"*.py
chmod 755 "$OUT/$NAME/files/patch-charge.py"
chmod 755 "$OUT/$NAME/files/patch-webopt.py"
chmod 755 "$OUT/$NAME/files/patch-plugins-sync.py"
chmod 755 "$OUT/$NAME/files/patch-plugin-safety.py"
chmod 755 "$OUT/$NAME/files/e5-mms.init"
chmod 755 "$OUT/$NAME/files/e5-deepsleep" "$OUT/$NAME/files/e5-deepsleep.init"
chmod 755 "$OUT/$NAME/files/e5-powersam" "$OUT/$NAME/files/e5-powersam.init"
chmod 755 "$OUT/$NAME/files/e5-healthcheck"
chmod 755 "$OUT/$NAME/files/e5-usb-recover" "$OUT/$NAME/files/e5-usb-guard-check" \
         "$OUT/$NAME/files/e5-usb-guard.init"
chmod 755 "$OUT/$NAME/files/sms-sync/"*.sh "$OUT/$NAME/files/sms-sync/"*.init \
         "$OUT/$NAME/files/sms-sync/sms-sync.py"
chmod 755 "$OUT/$NAME/files/modem-guard/e5-modem-guard" \
         "$OUT/$NAME/files/modem-guard/e5-modem-guard.init" \
         "$OUT/$NAME/files/modem-guard/install.sh"
chmod 644 "$OUT/$NAME/files/modem-guard/modem-guard.conf"

# 不把本机测试产生的 Python 字节码带进发布包
find "$OUT/$NAME" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$OUT/$NAME" -name '*.pyc' -delete 2>/dev/null || true

tar -czf "$OUT/$NAME.tar.gz" -C "$OUT" "$NAME"
(cd "$OUT" && sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256")

echo "已生成 $OUT/$NAME.tar.gz"
cat "$OUT/$NAME.tar.gz.sha256"
