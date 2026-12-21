#!/usr/bin/env bash
# Model-checks Capture.tla with TLC. Needs Java 11 or newer and, the first
# time, a download of the TLA+ tools.
set -euo pipefail
cd "$(dirname "$0")"

version=1.7.4
sha256=936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88
jar=.tools/tla2tools-$version.jar

if [ ! -f "$jar" ]; then
    mkdir -p .tools
    curl -fsSL -o "$jar.part" "https://github.com/tlaplus/tlaplus/releases/download/v$version/tla2tools.jar"
    echo "$sha256  $jar.part" | sha256sum -c - > /dev/null
    mv "$jar.part" "$jar"
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

tlc() {
    java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -config "$1" -metadir "$work/$1" -deadlock Capture.tla
}

echo "One consumer: every property must hold."
if ! tlc OneConsumer.cfg > "$work/one.log"; then
    cat "$work/one.log"
    exit 1
fi
grep -E "No error has been found|distinct states found" "$work/one.log"

echo "Two consumers: TLC must find the message stored after an opt-out."
tlc TwoConsumers.cfg > "$work/two.log" || true
if ! grep -q "Invariant NothingStoredWhileOptedOut is violated" "$work/two.log"; then
    cat "$work/two.log"
    echo "Expected a violation with two consumers. If the protocol is now safe"
    echo "with two, move that invariant's check into the passing run above."
    exit 1
fi
echo "Found, as expected. The service must run as a single replica."
