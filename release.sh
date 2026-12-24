#!/bin/bash
# Udgiver VERSION fra main som en underskrevet GitHub-udgivelse. Køres på udviklingsmaskinen, aldrig på serveren.
#   LLM_SIGN_KEY=<privat nøgle> bash release.sh --dry-run <mappe>   lav og kontrollér pakken, udgiv intet
#   LLM_SIGN_KEY=<privat nøgle> bash release.sh --publish           lav, kontrollér og udgiv
set -euo pipefail
NAMESPACE=llm-server-release
SIGNER=release@llm-server
NAME=llm-server.tar.gz
die() { echo "FEJL: $*" >&2; exit 1; }
case "${1:-}" in --dry-run) OUT=${2:?mangler en mappe}; mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd) ;; --publish) OUT=$(mktemp -d) ;; *) die "brug: --dry-run <mappe> | --publish" ;; esac
KEY=${LLM_SIGN_KEY:?sæt LLM_SIGN_KEY til den private nøgle}
cd "$(dirname "$0")"
COMMIT=$(git rev-parse 'main^{commit}')
VERSION=$(git show "$COMMIT:VERSION" | head -n1)
[[ $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "VERSION er ikke X.Y.Z"
[ "$(git show "$COMMIT:release.pub" | cut -d' ' -f1,2)" = "$(tr -d '\r' < "$KEY.pub" | cut -d' ' -f1,2)" ] || die "nøglen passer ikke til release.pub; serverne ville afvise pakken"
git show "$COMMIT:CHANGELOG.md" > "$OUT/changelog"
[ "$(grep -m1 '^## ' "$OUT/changelog" | cut -d' ' -f2)" = "$VERSION" ] || die "øverste afsnit i CHANGELOG.md er ikke $VERSION"
awk '/^## /{n++} n==1 && !/^## /' "$OUT/changelog" > "$OUT/notes.md"; rm -f "$OUT/changelog"

rm -f "$OUT/$NAME" "$OUT/$NAME.sig"
git archive --format=tar --prefix=llm-server/ "$COMMIT" | gzip -n -9 > "$OUT/$NAME"
ssh-keygen -Y sign -f "$KEY" -n "$NAMESPACE" "$OUT/$NAME" >/dev/null 2>&1
printf '%s namespaces="%s" %s\n' "$SIGNER" "$NAMESPACE" "$(cut -d' ' -f1,2 "$KEY.pub")" > "$OUT/signers"
ssh-keygen -Y verify -f "$OUT/signers" -I "$SIGNER" -n "$NAMESPACE" -s "$OUT/$NAME.sig" < "$OUT/$NAME" >/dev/null || die "underskriften kan ikke kontrolleres"
rm -f "$OUT/signers"
echo "v$VERSION er pakket og underskrevet i $OUT"
[ "$1" = --publish ] || exit 0
git fetch -q origin main
[ "$(git rev-parse origin/main)" = "$COMMIT" ] || die "main er ikke det samme som origin/main"
gh release create "v$VERSION" "$OUT/$NAME" "$OUT/$NAME.sig" --target "$COMMIT" --title "LLM-server $VERSION" --notes-file "$OUT/notes.md"
