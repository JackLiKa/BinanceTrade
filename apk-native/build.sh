#!/usr/bin/env bash
# 原生 Kotlin 版 APK 构建（无 Gradle、无 androidx，只依赖 android.jar + kotlin-stdlib）
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_SDK:-/home/wmac/android-sdk}"
BUILD_TOOLS="${BUILD_TOOLS:-$SDK/android-14}"
PLATFORM="${PLATFORM:-$SDK/android-34/android.jar}"
KOTLINC_JAR="${KOTLINC_JAR:-/home/wmac/kotlinc/embeddable.jar}"
KOTLIN_STDLIB="${KOTLIN_STDLIB:-/home/wmac/kotlinc/kotlin-stdlib.jar}"
OUT="$HERE/build"
KEYSTORE="${KEYSTORE:-$HERE/native.jks}"
VERSION_CODE="${VERSION_CODE:-14}"
VERSION_NAME="${VERSION_NAME:-0.5.0}"
APK="${APK:-$HERE/binancetrade-native.apk}"

if [ ! -f "$KEYSTORE" ]; then
  keytool -genkeypair -keystore "$KEYSTORE" -alias gridtrade -keyalg RSA -keysize 2048 \
    -validity 10000 -storepass gridtrade -keypass gridtrade \
    -dname "CN=Binancetrade, OU=Research, O=Local, S=Local, C=US" >/dev/null 2>&1
  echo "已生成新签名 $KEYSTORE（与旧 WebView 版不同，安装前需卸载旧版）"
fi
for f in "$PLATFORM" "$KOTLINC_JAR" "$KOTLIN_STDLIB" "$KEYSTORE"; do
  [ -f "$f" ] || { echo "缺少 $f" >&2; exit 1; }
done
for t in aapt2 d8 zipalign apksigner; do
  [ -x "$BUILD_TOOLS/$t" ] || { echo "缺少 $BUILD_TOOLS/$t" >&2; exit 1; }
done

rm -rf "$OUT"; mkdir -p "$OUT/classes" "$OUT/dex" "$OUT/gen"

# 1) 资源
echo "== 资源编译"
"$BUILD_TOOLS/aapt2" compile --dir "$HERE/res" -o "$OUT/res.zip"
"$BUILD_TOOLS/aapt2" link -o "$OUT/unsigned.apk" -I "$PLATFORM" \
  --manifest "$HERE/AndroidManifest.xml" "$OUT/res.zip" \
  --min-sdk-version 26 --target-sdk-version 34 \
  --version-code "$VERSION_CODE" --version-name "$VERSION_NAME"

# 2) Kotlin 编译
echo "== Kotlin 编译"
java -cp "$KOTLINC_JAR:$KOTLIN_STDLIB:/home/wmac/kotlinc/kotlinx-coroutines-core-jvm.jar:/home/wmac/kotlinc/kotlin-reflect-2.0.21.jar:/home/wmac/kotlinc/kotlin-script-runtime-2.0.21.jar:/home/wmac/kotlinc/trove.jar:/home/wmac/kotlinc/annotations.jar" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler -no-stdlib -no-reflect -jvm-target 17 \
  -classpath "$PLATFORM:$KOTLIN_STDLIB" \
  -d "$OUT/classes" \
  $(find "$HERE/src" -name '*.kt')

# 3) dex（把 kotlin-stdlib 一起打进去）
echo "== 生成 dex"
"$BUILD_TOOLS/d8" --lib "$PLATFORM" --min-api 26 --output "$OUT/dex" \
  $(find "$OUT/classes" -name '*.class') "$KOTLIN_STDLIB"

cp "$OUT/unsigned.apk" "$OUT/unaligned.apk"
python3 - "$OUT/unaligned.apk" "$OUT/dex/classes.dex" <<'PY'
import sys, zipfile
apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as zf:
    zf.write(dex, "classes.dex")
PY

# 4) 对齐与签名
echo "== 对齐签名"
"$BUILD_TOOLS/zipalign" -f 4 "$OUT/unaligned.apk" "$OUT/aligned.apk"
"$BUILD_TOOLS/apksigner" sign --ks "$KEYSTORE" --ks-key-alias gridtrade \
  --ks-pass pass:gridtrade --key-pass pass:gridtrade \
  --out "$APK" "$OUT/aligned.apk"
"$BUILD_TOOLS/apksigner" verify --print-certs "$APK" | head -3
ls -lh "$APK"
