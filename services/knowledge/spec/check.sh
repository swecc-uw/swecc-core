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

must_hold() {
    if ! tlc "$1" > "$work/$1.log"; then
        cat "$work/$1.log"
        exit 1
    fi
    grep -E "No error has been found|distinct states found" "$work/$1.log"
}

echo "One consumer: the database must end up exactly as publish order says."
must_hold OneConsumer.cfg

echo "Two consumers: a delete, opt-out or leave must still always win."
must_hold TwoConsumers.cfg

echo "Backfill, one consumer: history sent again long after must match publish order too."
must_hold Backfill.cfg

echo "Backfill, two consumers: nothing a member removed may come back."
must_hold BackfillTwoConsumers.cfg

echo "Backfill, opt-out purges forgotten after a week: TLC must find the message that comes back."
tlc BackfillForgetful.cfg > "$work/forgetful.log" || true
if ! grep -q "Invariant RemovalsAlwaysWin is violated" "$work/forgetful.log"; then
    cat "$work/forgetful.log"
    echo "Expected a violation when an opt-out purge is forgotten. If a backfill is"
    echo "now safe without keeping it, drop member_purge.keep and this check."
    exit 1
fi
echo "Found, as expected: which is why the service keeps an opt-out purge for good."

echo "Admin purge or delete, two consumers: what it removed may not be stored after it."
must_hold AdminRemovals.cfg

echo "Backfill after admin removals, two consumers: nothing an admin removed may come back."
must_hold BackfillAdmin.cfg

echo "Backfill, admin removals forgotten after a week: TLC must find the message that comes back."
tlc BackfillAdminForgetful.cfg > "$work/admin.log" || true
if ! grep -q "Invariant RemovalsAlwaysWin is violated" "$work/admin.log"; then
    cat "$work/admin.log"
    echo "Expected a violation when an admin removal is forgotten. If a backfill is"
    echo "now safe without keeping it, drop withheld_message.keep and this check."
    exit 1
fi
echo "Found, as expected: which is why the service keeps an admin removal for good."

echo "Two consumers: TLC must find that publish order is not always kept."
tlc TwoConsumersInOrder.cfg > "$work/order.log" || true
if ! grep -q "Invariant MatchesPublishOrder is violated" "$work/order.log"; then
    cat "$work/order.log"
    echo "Expected a violation with two consumers. If the protocol now keeps"
    echo "publish order with two, move this check into the passing runs above."
    exit 1
fi
echo "Found, as expected: with two consumers the service can skip more than it should, never less."
