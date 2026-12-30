#!/bin/sh
set -eu
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
javac -encoding UTF-8 -d "$tmp" src/SiteAddress.java test/SiteAddressTest.java
java -cp "$tmp" cn.benchuat.mujian.SiteAddressTest
