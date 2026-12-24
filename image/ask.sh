#!/bin/sh
# Kører i Debians installationsprogram (busybox) før disken: spørger om de to adresser, firewallen skal bruge.
. /usr/share/debconf/confmodule
db_x_loadtemplatefile /cdrom/llm/questions.templates llm

# $1 = svaret, $2 = 1, hvis det må være et net
valid() {
  echo "$1" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}(/[0-9]{1,2})?$' || return 1
  m=32; case "$1" in */*) m=${1#*/}; [ "$2" = 1 ] || return 1 ;; esac
  [ "$m" -ge 8 ] && [ "$m" -le 32 ] || return 1
  a=${1%%/*}
  for o in $(echo "$a" | tr . ' '); do
    case "$o" in 0?*) return 1 ;; esac
    [ "$o" -le 255 ] || return 1
  done
  case "$a" in
    10.*) return 0 ;;
    192.168.*) [ "$m" -ge 16 ] ;;
    172.*) o=${a#172.}; o=${o%%.*}; [ "$o" -ge 16 ] && [ "$o" -le 31 ] && [ "$m" -ge 12 ] ;;
    *) return 1 ;;
  esac
}

ask() {
  while :; do
    db_fset "$1" seen false
    db_input critical "$1" || true
    db_go || true
    db_get "$1"
    valid "$RET" "$2" && return 0
    db_fset llm/invalid seen false
    db_input critical llm/invalid || true
    db_go || true
  done
}

ask llm/client 0; C=$RET
ask llm/admin 1; A=$RET
printf 'CLIENT=%s\nADMIN=%s\n' "$C" "$A" > /tmp/llm-answers
