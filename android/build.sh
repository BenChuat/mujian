#!/bin/sh
# No Gradle daemon, downloaded build plugin, native ABI or baked-in user token.
# Run in a JDK 17 environment with platform 36 and Build Tools 36.0.0.
set -eu
cd "$(dirname "$0")"
: "${ANDROID_HOME:?Set ANDROID_HOME}"
tools="$ANDROID_HOME/build-tools/36.0.0"
android="$ANDROID_HOME/platforms/android-36/android.jar"
lib="${LIB_DIR:-/libs}"
sh fetch-libs.sh "$lib" --verify
deps="$lib/annotations-13.0.jar:$lib/kotlin-stdlib-1.9.25.jar:$lib/okio-jvm-3.6.0.jar:$lib/okhttp-4.12.0.jar:$lib/core-3.5.3.jar"
out="${OUT:-$PWD/out}"
keydir="${SIGNING_DIR:?Set SIGNING_DIR to the protected signing folder}"
mkdir -p "$out"
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/gen" "$tmp/classes" "$tmp/dex" "$tmp/assets"
cp ../LICENSE ../NOTICE ../THIRD_PARTY_NOTICES.md "$tmp/assets/"
cp AndroidManifest.xml "$tmp/AndroidManifest.xml"
origin=https://ppt.benchuat.cn:9696
test=false
version=$(sed -n 's/.*android:versionName="\([0-9.]*\)".*/\1/p' "$tmp/AndroidManifest.xml")
code=$(sed -n 's/.*android:versionCode="\([0-9]*\)".*/\1/p' "$tmp/AndroidManifest.xml")
test -n "$version" && test -n "$code"
name="Mujian-$version.apk"
case "${1-release}" in
  release) ;;
  test)
    origin=http://127.0.0.1:8082
    test=true
    name=Mujian-local-test.apk
    sed -i -e 's/android:usesCleartextTraffic="false"/android:usesCleartextTraffic="true" android:debuggable="true"/' \
      -e 's/android:name=".ScanActivity"/android:name="cn.benchuat.mujian.ScanActivity"/' \
      -e 's/android:name=".Controller"/android:name="cn.benchuat.mujian.Controller"/' \
      -e 's/android:label="幕间"/android:label="幕间 QA"/' "$tmp/AndroidManifest.xml"
    ;;
  *) echo "usage: sh build.sh [test|release]" >&2;exit 2 ;;
esac
cat > "$tmp/gen/Build.java" <<EOF
package cn.benchuat.mujian;
final class Build {
    static final boolean TEST = $test;
    static final String ORIGIN = "$origin", VERSION = "$version";
    static final int CODE = $code;
}
EOF
"$tools/aapt2" compile --dir res -o "$tmp/res.zip"
set -- -I "$android" --manifest "$tmp/AndroidManifest.xml" --java "$tmp/gen" -o "$tmp/base.apk"
if [ "$test" = true ]; then set -- "$@" --rename-manifest-package cn.benchuat.mujian.qa; fi
"$tools/aapt2" link "$@" -A "$tmp/assets" "$tmp/res.zip"
javac -J-Xmx256m -encoding UTF-8 -source 8 -target 8 -bootclasspath "$android:$tools/core-lambda-stubs.jar" \
  -classpath "$deps" -d "$tmp/classes" src/*.java "$tmp/gen/Build.java" "$tmp"/gen/cn/benchuat/mujian/*.java
jar cf "$tmp/all.jar" -C "$tmp/classes" .
IFS=:; set -- $deps; unset IFS
"$tools/d8" -JXmx680m --thread-count 2 --release --min-api 26 --lib "$android" --output "$tmp/dex" "$tmp/all.jar" "$@"
(cd "$tmp/dex" && zip -q "$tmp/base.apk" classes*.dex)
python3 -B resources.py "$lib/okhttp-4.12.0.jar" "$tmp/base.apk"
"$tools/zipalign" -f -p 4 "$tmp/base.apk" "$tmp/aligned.apk"
"$tools/apksigner" sign --ks "$keydir/signing.p12" --ks-key-alias mujian \
  --ks-pass "file:$keydir/signing.pass" --v4-signing-enabled false --out "$tmp/final.apk" "$tmp/aligned.apk"
"$tools/apksigner" verify --verbose --print-certs "$tmp/final.apk"
"$tools/zipalign" -c 4 "$tmp/final.apk"
python3 -B verify_native.py "$tmp/final.apk"
"$tools/aapt" dump badging "$tmp/final.apk" | grep -E '^(package:|sdkVersion|targetSdkVersion|application:|launchable-activity|uses-permission|application-debuggable)'
cp "$tmp/final.apk" "$out/$name"
(cd "$out" && sha256sum "$name" | tee "$name.sha256")
