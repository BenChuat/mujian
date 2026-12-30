#!/bin/sh
# Run once on a connected build host. The signing build itself stays offline.
set -eu
dir=$1
mkdir -p "$dir"
while read -r hash artifact; do
    jar=$dir/$(basename "$artifact").jar
    if ! test -f "$jar"; then
        [ "${2:-}" != --verify ] || { echo "Missing $jar" >&2; exit 1; }
        curl -fsS --retry 2 --max-time 120 -o "$jar.tmp" "https://repo.maven.apache.org/maven2/$artifact.jar"
        echo "$hash  $jar.tmp" | sha256sum -c -
        mv "$jar.tmp" "$jar"
    fi
    echo "$hash  $jar" | sha256sum -c -
done <<'LIBS'
8d8064c1636fdaef7189dd9055c7d59950a8940a12f2293956446ec3c109fd82 com/google/zxing/core/3.5.3/core-3.5.3
b1050081b14bb7a3a7e55a4d3ef01b5dcfabc453b4573a4fc019767191d5f4e0 com/squareup/okhttp3/okhttp/4.12.0/okhttp-4.12.0
67543f0736fc422ae927ed0e504b98bc5e269fda0d3500579337cb713da28412 com/squareup/okio/okio-jvm/3.6.0/okio-jvm-3.6.0
f9cdcdbff1f5de85380ae526977e683726c2aa42db1ed6e6e50ae89e496e95fd org/jetbrains/kotlin/kotlin-stdlib/1.9.25/kotlin-stdlib-1.9.25
ace2a10dc8e2d5fd34925ecac03e4988b2c0f851650c94b8cef49ba1bd111478 org/jetbrains/annotations/13.0/annotations-13.0
LIBS
