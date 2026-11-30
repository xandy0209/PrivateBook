#!/bin/bash
# ---------------------------------------------------------------------------
# 私人手册（privatebook）fpk 构建脚本 —— 与 FnStyle 同一确定性打包纪律
#
# 产出 privatebook_<version>_all.fpk
#   fpk = tar.gz，内部结构：
#     app.tgz      ← app/ 目录整体打包（ui + 内嵌 config/）
#     cmd/         ← 安装/启动/卸载脚本
#     config/      ← privilege + resource
#     manifest     ← 应用元数据（版本号唯一权威来源）
#     wizard/      ← 占位（⚠️ 不打包 wizard/uninstall —— 铁律 B）
#     ICON.PNG(64) / ICON_256.PNG(256)
#
# ⚠️ 确定性构建：gzip -n + 固定 mtime + 文件排序 + 0:0 属主
#    （同一份源码两次构建产物逐字节一致，README 校验值永远对得上）
# ⚠️ manifest.checksum = 内层 app.tgz 的 MD5（不是 fpk 的 MD5）
# ---------------------------------------------------------------------------
set -euo pipefail

cd "$(dirname "$0")"

APP_NAME="privatebook"
PLATFORM="all"

if [ "${1:-}" = "--clean" ]; then
    echo "[clean] 清理旧的 fpk 与 app.tgz"
    rm -f ./*.fpk ./app.tgz
fi

# ---- 1. 读取版本号 ----
if [ ! -f manifest ]; then
    echo "[fail] 找不到 manifest" >&2
    exit 1
fi
VERSION="$(awk -F= '/^version[[:space:]]*=/ {gsub(/[[:space:]]/, "", $2); print $2}' manifest)"
if [ -z "$VERSION" ]; then
    echo "[fail] 无法从 manifest 解析 version" >&2
    exit 1
fi

APPNAME_IN_MANIFEST="$(awk -F= '/^appname[[:space:]]*=/ {gsub(/[[:space:]]/, "", $2); print $2}' manifest)"
if [ "$APPNAME_IN_MANIFEST" != "$APP_NAME" ]; then
    echo "[fail] manifest 的 appname=$APPNAME_IN_MANIFEST，与脚本预期 $APP_NAME 不一致" >&2
    exit 1
fi

OUT="${APP_NAME}_${VERSION}_${PLATFORM}.fpk"

echo "[1/6] 版本号: $VERSION"

# ---- 2. 必需文件检查 ----
REQUIRED="manifest app/ui/privatebook_app.py app/ui/privatebook_server.py app/ui/index.cgi app/ui/index.html app/ui/static/app.js app/ui/static/app.css app/ui/images/icon_64.png app/ui/images/icon_256.png app/ui/desktop_entry.py app/ui/config cmd/main cmd/install_callback cmd/uninstall_callback ICON.PNG ICON_256.PNG"
for f in $REQUIRED; do
    if [ ! -e "$f" ]; then
        echo "[fail] 缺少必需文件: $f" >&2
        exit 1
    fi
done
echo "[2/6] 必需文件检查通过"

# ---- 3. 打包 app/ → app.tgz（内含 config/）----
echo "[3/6] 打包 app/ → app.tgz"
rm -f app.tgz
TMP_APP="$(mktemp -d)"
TMP_OUT=""
trap 'rm -rf "$TMP_APP" ${TMP_OUT:+"$TMP_OUT"}' EXIT
cp -R app/. "$TMP_APP/"
if [ -d config ]; then
    rm -rf "$TMP_APP/config"
    cp -R config "$TMP_APP/config"
fi

BUILD_EPOCH="202001010000"

normalize_mtimes() {
    local dir="$1"
    find "$dir" -exec touch -t "$BUILD_EPOCH" {} + 2>/dev/null || true
}

portable_find_sorted() {
    ( cd "$1" && find . -mindepth 1 \
        \( -name '__pycache__' -o -name '.DS_Store' \) -prune -o \
        -type f ! -name '*.pyc' -print | sed 's|^\./||' | LC_ALL=C sort )
}

normalize_mtimes "$TMP_APP"
APP_FILES="$(portable_find_sorted "$TMP_APP")"
tar --owner=0 --group=0 --numeric-owner \
    -cf - -C "$TMP_APP" $APP_FILES | gzip -n -9 > app.tgz

APP_TGZ_MD5="$(md5 -q app.tgz)"

# ---- 4. 写入 manifest checksum ----
echo "[4/5] 写入 manifest checksum（= app.tgz 的 MD5）"
if grep -qE '^[[:space:]]*checksum[[:space:]]*=' manifest; then
    sed -i.bak -E "s|^[[:space:]]*checksum[[:space:]]*=.*$|checksum              = ${APP_TGZ_MD5}|" manifest
    rm -f manifest.bak
else
    printf 'checksum              = %s\n' "$APP_TGZ_MD5" >> manifest
fi
echo "      checksum = $APP_TGZ_MD5"

# ---- 5. 组装 fpk ----
echo "[5/6] 组装 $OUT"
rm -f "$OUT"
mkdir -p dist
TMP_OUT="$(mktemp -d)"
for entry in manifest app.tgz cmd config wizard ICON.PNG ICON_256.PNG; do
    cp -R "$entry" "$TMP_OUT/"
done
normalize_mtimes "$TMP_OUT"
OUT_FILES="$(portable_find_sorted "$TMP_OUT")"
tar --owner=0 --group=0 --numeric-owner \
    -cf - -C "$TMP_OUT" $OUT_FILES | gzip -n -9 > "$OUT"
cp -f "$OUT" dist/

# ---- 6. 校验产出 ----
echo "[6/6] 校验产出"
if [ ! -s "$OUT" ]; then
    echo "[fail] 产出的 fpk 为空" >&2
    exit 1
fi
SIZE="$(wc -c < "$OUT" | tr -d ' ')"
MD5="$(md5 -q "$OUT")"
SHA256="$(shasum -a 256 "$OUT" | cut -d' ' -f1)"

echo ""
echo "构建完成"
echo "  文件    : ${OUT}（已复制到 dist/）"
echo "  大小    : $SIZE 字节"
echo "  fpk MD5 : $MD5"
echo "  fpk SHA : $SHA256"
echo "  内层 app.tgz MD5（= manifest.checksum）: $APP_TGZ_MD5"
echo ""
echo "建议在 NAS 上先做 dry-run 校验："
echo "  appcenter-cli install-fpk $OUT --dry-run --yes"
