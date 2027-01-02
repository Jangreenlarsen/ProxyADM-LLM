#!/bin/bash
# Prøver llm-update med opdigtede pakker og en stedfortræder for install.sh. Køres som root i en Debian 13-container.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf -- "$T"' EXIT
export LLM_SETUP=$T/setup LLM_UPDATE_BASE=file://$T/web
mkdir -p "$T/setup" "$T/web"
ssh-keygen -q -t ed25519 -N '' -f "$T/key"; ssh-keygen -q -t ed25519 -N '' -f "$T/other"
bad=0
stub() {   # $1 mappe, $2 version, $3 udgangskode
  printf '%s\n' "$2" > "$1/VERSION"; echo a/b > "$1/REPO"; cp "$T/key.pub" "$1/release.pub"
  printf '## %s\n\n- nyt i %s\n\n## gammelt\n\n- skal ikke ses\n' "$2" "$2" > "$1/CHANGELOG.md"
  printf '#!/bin/bash\nH=$(cd "$(dirname "$0")" && pwd)\ncp "$H"/* "$LLM_SETUP/"\nexit %s\n' "$3" > "$1/install.sh"
}
pack() {   # $1 version, $2 udgangskode, $3 nøgle, $4 navnerum
  rm -rf "$T/p" "$T"/web/*; mkdir -p "$T/p/llm-server"; stub "$T/p/llm-server" "$1" "$2"
  tar -czf "$T/web/llm-server.tar.gz" -C "$T/p" llm-server
  ssh-keygen -q -Y sign -f "$T/$3" -n "$4" "$T/web/llm-server.tar.gz" 2>/dev/null
}
expect() {   # $1 navn, $2 kode, $3 tekst, $4 version bagefter, $5... kald
  local name=$1 code=$2 text=$3 after=$4 out rc; shift 4
  out=$(bash "$HERE/llm-update" "$@" 2>&1); rc=$?
  if [ "$rc" = "$code" ] && [[ $out == *"$text"* ]] && [ "$(cat "$T/setup/VERSION")" = "$after" ]; then echo "ok    $name"
  else echo "FEJL  $name (kode $rc, version $(cat "$T/setup/VERSION")): $out"; bad=1; fi
}
NS=llm-server-release
stub "$T/setup" 0.9.0 0
expect "ingen udgivelse" 1 "kunne ikke hentes" 0.9.0 --check
pack 0.10.0 0 key $NS
expect "ny version findes (0.10 > 0.9)" 0 "nyt i 0.10.0" 0.9.0 --check
[[ $(bash "$HERE/llm-update" --check) != *"skal ikke ses"* ]] || { echo "FEJL  viser gamle noter"; bad=1; }
expect "installeres" 0 "Opdateret til version 0.10.0" 0.10.0 --apply
expect "samme version" 3 "nyeste version" 0.10.0 --check
pack 0.9.9 0 key $NS;        expect "ældre version afvises" 0 "nyeste version" 0.10.0 --apply
pack 0.11.0 0 other $NS;     expect "forkert nøgle afvises" 1 "underskrift" 0.10.0 --apply
pack 0.11.0 0 key proxyadm-release; expect "forkert navnerum afvises" 1 "underskrift" 0.10.0 --apply
pack 0.11.0 0 key $NS; echo x >> "$T/web/llm-server.tar.gz"; expect "ændret pakke afvises" 1 "underskrift" 0.10.0 --apply
pack 0.11.0 0 key $NS; rm "$T/web/llm-server.tar.gz.sig"; expect "manglende underskrift afvises" 1 "kunne ikke hentes" 0.10.0 --apply
pack 0.11.0 1 key $NS;       expect "fejlet installation rulles tilbage" 1 "0.10.0 kører igen" 0.10.0 --apply
pack x 0 key $NS;            expect "ugyldigt nummer afvises" 1 "gyldigt versionsnummer" 0.10.0 --apply
pack 0.11.0 0 key $NS; exec 7>>/run/llm-server-install.lock; flock -n 7
expect "en anden ændring i gang: intet rulles tilbage" 1 "intet er ændret" 0.10.0 --apply
exec 7>&-
[ -z "$(ls -d /var/tmp/llm-update.* 2>/dev/null)" ] || { echo "FEJL  midlertidige mapper ligger tilbage"; bad=1; }
exit $bad
