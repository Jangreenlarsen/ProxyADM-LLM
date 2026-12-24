#!/bin/bash
# Første start efter ISO'en: kører install.sh med svarene fra installationen og viser forløbet på konsollen.
# Fejler noget (fx intet internet), prøver systemd igen hvert minut, og hentningen fortsætter, hvor den slap.
set -uo pipefail
IMG=/opt/llm-image
LOG=/var/log/llm-firstboot.log
ISSUE=/etc/issue.d/llm.issue
answer() { sed -n "s/^$1=//p" "$IMG/answers" | head -n1; }
show() { printf '\n%s\n\n' "$1" > "$ISSUE.new" && mv "$ISSUE.new" "$ISSUE"; agetty --reload 2>/dev/null || true; }

progress() {
  while sleep 20; do
    step=$(grep -a '^== ' "$LOG" | tail -n1 | cut -c4-)
    part=$(find /srv/llm-server/models -name '*.part' -printf '%s\n' 2>/dev/null | head -n1)
    show "LLM-serveren gøres klar: ${step:-starter}${part:+ - $((part / 1000000)) MB hentet}
Log: sudo tail -f $LOG"
  done
}

: > "$LOG"
show "LLM-serveren gøres klar: starter"
progress & P=$!
bash "$IMG/install.sh" --client "$(answer CLIENT)" --admin "$(answer ADMIN)" >> "$LOG" 2>&1 </dev/null
RC=$?
kill "$P" 2>/dev/null; wait "$P" 2>/dev/null
if [ "$RC" = 0 ]; then
  rm -f "$IMG/answers"
  show "LLM-serveren er klar.
$(sed -n '/^Færdig/,$p' "$LOG" | tail -n +2)
  Log ind som llmadmin: menuen åbner selv."
else
  show "LLM-serveren er ikke klar endnu; der prøves igen om et minut.
$(grep -a '^FEJL' "$LOG" | tail -n1)
Log: sudo less $LOG"
fi
exit "$RC"
