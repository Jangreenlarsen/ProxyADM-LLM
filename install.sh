#!/bin/bash
# Installerer en lokal LLM-server på Debian 13: llama.cpp med Gemma 4 eller Qwen4, https, API-nøgle og firewall.
# Køres som root. Kan køres igen: det, der allerede er på plads, springes over. Se README.md.
set -euo pipefail
export LC_ALL=C.UTF-8 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
umask 022

# llama.cpp's version er låst i build-llama.sh, modellernes herunder: commit og kontrolsum skal passe, ellers stopper scriptet
ETC=/etc/llm-server
OPT=/opt/llm-server
DATA=/srv/llm-server
SVC=llm-server
SVC_USER=llm
MANAGE=llm-manage          # administrationstjenesten: egen bruger, egen nøgle; bestillinger udføres af root-enheden llm-action
MANAGE_PORT=8444
UPLOAD=llm-upload         # upload af modelfiler fra en pc på admin-nettet; egen bruger
UPLOAD_PORT=8445
HERE=$(cd "$(dirname "$0")" && pwd)

say()  { printf '\n== %s\n' "$*"; }
die()  { printf 'FEJL: %s\n' "$*" >&2; exit 1; }
usage() {
  cat <<'TXT'
Brug: ./install.sh [--client ADRESSE[,ADRESSE]] [--admin NET[,NET]] [valg]

  --client   maskinen, der må bruge API'et (proxyen)
  --admin    adresser eller net, der må logge ind med SSH
  --model    26b (kræver 24 GB RAM), e4b (mindre reserve, 8 GB RAM) eller qwen4 (til natanalysen, 40 GB RAM).
             Standard: 26b, hvis der er RAM til den
  --make-room  er der ikke plads på disken, slettes de andre modeller, før den nye hentes
  --port     API'ets port (standard 8443)
  --cpu      auto (standard) eller avx (byg som til en CPU uden AVX2/FMA)
  --new-key  lav en ny API-nøgle          --new-cert  lav et nyt certifikat
  --new-manage-key  lav en ny administrationsnøgle (proxyen spørger om serverens tilstand på port 8444)
Mangler --client eller --admin, spørger scriptet. Svarene huskes til næste kørsel.
TXT
}

# ---------- valg ----------
LOCK=/run/llm-server-install.lock
CLIENT= ADMIN= MODEL= PORT= CPU=auto NEW_KEY=0 NEW_CERT=0 NEW_MANAGE=0 MAKE_ROOM=0
[ "$(id -u)" = 0 ] || { usage; die "skal køres som root"; }
A_CLIENT= A_ADMIN= A_MODEL= A_PORT=
while [ $# -gt 0 ]; do
  case $1 in
    --client|--admin|--model|--port|--cpu) [ $# -ge 2 ] || die "$1 mangler en værdi" ;;&
    --client) A_CLIENT=$2; shift 2 ;;
    --admin) A_ADMIN=$2; shift 2 ;;
    --model) A_MODEL=$2; shift 2 ;;
    --port) A_PORT=$2; shift 2 ;;
    --cpu) CPU=$2; shift 2 ;;
    --new-key) NEW_KEY=1; shift ;;
    --new-cert) NEW_CERT=1; shift ;;
    --new-manage-key) NEW_MANAGE=1; shift ;;
    --make-room) MAKE_ROOM=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; die "ukendt valg: $1" ;;
  esac
done
# Gemte svar læses som data, aldrig som kode
saved() { [ -f "$ETC/install.conf" ] && sed -n "s/^$1=//p" "$ETC/install.conf" | head -n1 || true; }
CLIENT=${A_CLIENT:-$(saved CLIENT)}; ADMIN=${A_ADMIN:-$(saved ADMIN)}
MODEL=${A_MODEL:-$(saved MODEL)}; PORT=${A_PORT:-$(saved PORT)}
RAM=$(awk '/^MemTotal/{print int($2/1000000)}' /proc/meminfo)
if [ -z "$MODEL" ]; then if [ "$RAM" -ge 24 ]; then MODEL=26b; else MODEL=e4b; fi; fi
PORT=${PORT:-8443}
if [ -z "$CLIENT" ] && [ -t 0 ]; then read -rp "Proxyens adresse (den eneste, der må bruge API'et): " CLIENT; fi
if [ -z "$ADMIN" ] && [ -t 0 ]; then read -rp "Net, der må logge ind med SSH (fx 192.0.2.0/24): " ADMIN; fi
[ -n "$CLIENT" ] && [ -n "$ADMIN" ] || die "--client og --admin skal angives"

# M_PARTS: filnavn, størrelse og SHA-256 pr. fil. llama.cpp får den første og finder selv resten
case $MODEL in
  26b) M_REPO=ggml-org/gemma-4-26B-A4B-it-GGUF; M_REV=1ca99aae748b4b01f609fa51eb23682ee5f00b85
       M_NAME=gemma-4-26b-a4b; NEED_RAM=24; CTX=16384
       M_PARTS="gemma-4-26B-A4B-it-Q4_0.gguf 14618145824 d208665ab1cd3a69f7a9a4bc59430e8448c8093d9b06334f566ac59d6d504a03" ;;
  e4b) M_REPO=ggml-org/gemma-4-E4B-it-GGUF; M_REV=8903cb408c7df39cde2ed15fac397e6d7be92951
       M_NAME=gemma-4-e4b; NEED_RAM=8; CTX=16384
       M_PARTS="gemma-4-E4B-it-Q4_0.gguf 4590807392 a555b900214b477d8880e7832e0b8925e139b0159640036b09fe472b6f2097f2" ;;
  qwen4) M_REPO=ggml-org/Qwen4-35B-A3B-GGUF; M_REV=3491e7cd686ae33d406931faf76db98fc6cb9c06
       M_NAME=qwen4-35b-a3b; NEED_RAM=40; CTX=32768
       M_PARTS="Qwen4-35B-A3B-Q4_K_M-00001-of-00003.gguf 10948032 3541f3a49fa532033534566924d059f408365636fb0bb7e43743e3a1868e972c
Qwen4-35B-A3B-Q4_K_M-00002-of-00003.gguf 27989660224 5adee87dac6970b651dae0221d822f8ffbe99f3dbd49b9f654c750ae091a0634
Qwen4-35B-A3B-Q4_K_M-00003-of-00003.gguf 4897230240 70d8ede707bb6c36bdd91c3d728b76378e61a991177cdcc7b65bee70dde5f5e7" ;;
  # En model hentet udefra (ProxyADM): filerne og navnet står i modelregistret, og filerne ligger allerede på disken
  c[0-9a-f]*) spec=$(python3 -I "$HERE/manage.py" --model-spec "$MODEL") || die "den hentede model $MODEL findes ikke længere; vælg en anden med --model"
       read -r M_NAME NEED_RAM CTX <<<"${spec%%$'\n'*}"; M_REPO=; M_REV=
       M_PARTS=${spec#*$'\n'} ;;
  *) die "--model skal være 26b, e4b eller qwen4" ;;
esac
M_FILE=${M_PARTS%% *}
M_SIZE=$(awk '{s+=$2} END{printf "%.0f", s}' <<<"$M_PARTS")
[[ $PORT =~ ^[0-9]{1,5}$ ]] && [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ] || die "--port skal være 1024-65535"
[ "$PORT" != "$MANAGE_PORT" ] && [ "$PORT" != "$UPLOAD_PORT" ] || die "--port må ikke være $MANAGE_PORT eller $UPLOAD_PORT, som administrationen bruger"
case $CPU in auto|avx) ;; *) die "--cpu skal være auto eller avx" ;; esac

# ---------- 1. maskinen ----------
exec 9>"$LOCK"
flock -n 9 || die "installationen eller en anden ændring er allerede i gang"
say "1/9 Tjekker maskinen"
. /etc/os-release
[ "${ID:-}" = debian ] && [ "${VERSION_ID:-}" = 13 ] || die "kræver Debian 13 (fandt ${PRETTY_NAME:-ukendt})"
[ "$(uname -m)" = x86_64 ] || die "kræver x86_64"
[ -d /run/systemd/system ] || die "kræver systemd"
has() { grep -m1 '^flags' /proc/cpuinfo | grep -qw "$1"; }
has avx || die "CPU'en har ikke AVX. På ESXi: se VM'ens EVC/CPU-indstilling"
onoff() { if [ "$CPU" = auto ] && has "$1"; then echo ON; else echo OFF; fi; }
AVX2=$(onoff avx2) FMA=$(onoff fma) BMI2=$(onoff bmi2)
if has f16c; then F16C=ON; else F16C=OFF; fi
[ "$RAM" -ge "$NEED_RAM" ] || die "modellen $MODEL kræver $NEED_RAM GB RAM (fandt $RAM GB)"
mkdir -p "$DATA"
# Det, der mangler at blive hentet, og 4 GB til overs. De andre modeller slettes kun med --make-room, og kun når det er nok
missing() {
  local f size sha sum=0
  while read -r f size sha; do
    [ -f "$DATA/models/$f" ] || sum=$((sum + size - $(stat -c %s "$DATA/models/$f.part" 2>/dev/null || echo 0)))
  done <<<"$M_PARTS"
  echo "$sum"
}
UPLOADED=$(python3 -I "$HERE/manage.py" --uploaded-files 2>/dev/null || true)      # kan ikke hentes igen, så de slettes aldrig her
others() { [ ! -d "$DATA/models" ] || find "$DATA/models" -maxdepth 1 -type f \( -name '*.gguf' -o -name '*.gguf.part' \) -printf '%f %s\n' | awk -v keep="$(awk '{print $1; print $1 ".part"}' <<<"$M_PARTS" | paste -sd' ') $UPLOADED" 'BEGIN{n=split(keep,k," "); for(i=1;i<=n;i++) skip[k[i]]=1} !($1 in skip)'; }
MISSING=$(missing)
[ -n "$M_REPO" ] || [ "$MISSING" = 0 ] || die "modellens filer mangler; hent den igen fra ProxyADM"
if [ "$MISSING" -gt 0 ]; then
  FREE=$(df --output=avail -B1 "$DATA" | tail -n1); NEED=$((MISSING + 4000000000))
  if [ "$FREE" -lt "$NEED" ]; then
    ROOM=$(others | awk '{s+=$2} END{printf "%.0f", s}')
    [ $((FREE + ROOM)) -ge "$NEED" ] || die "for lidt diskplads i $DATA: der skal bruges $((NEED / 1000000000)) GB, og der er $((FREE / 1000000000)) GB ledig ($((ROOM / 1000000000)) GB mere uden de andre modeller). Slet en model i ProxyADM, eller gør disken større"
    [ "$MAKE_ROOM" = 1 ] || die "for lidt diskplads i $DATA: der skal bruges $((NEED / 1000000000)) GB, og der er $((FREE / 1000000000)) GB ledig. Med --make-room slettes de andre modeller først"
  fi
fi
DEST=$OPT/$(bash "$HERE/build-llama.sh" --name "$AVX2" "$FMA" "$BMI2" "$F16C")
echo "CPU: $(nproc) kerner, AVX2=$AVX2 FMA=$FMA F16C=$F16C. RAM: $RAM GB. Model: $M_NAME"

# ---------- 2. pakker ----------
say "2/9 Pakker"
export DEBIAN_FRONTEND=noninteractive
PKGS=(ca-certificates curl openssl libssl3t64 libgomp1 libstdc++6 nftables python3 iproute2 unattended-upgrades whiptail less openssh-client)
[ -x "$DEST/llama-server" ] || PKGS+=(git cmake ninja-build g++ libssl-dev)
if dpkg-query -W -f='${db:Status-Status}\n' "${PKGS[@]}" 2>/dev/null | grep -cx installed | grep -qx "${#PKGS[@]}"; then
  echo "allerede installeret"
else
  apt-get update -q </dev/null
  apt-get install -y -q --no-install-recommends "${PKGS[@]}" </dev/null
fi
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades

# Adresserne kontrolleres og skrives på fast form, før de bruges i firewall og systemd
nets() { python3 -I - "$@" <<'PY'
import ipaddress, sys
kind, text = sys.argv[1:3]
out = []
for t in filter(None, (x.strip() for x in text.split(","))):
    try:
        n = ipaddress.IPv4Network(t, strict=False)
    except ValueError:
        sys.exit(f"FEJL: {t!r} er ikke en IPv4-adresse eller et net")
    if kind == "client" and n.prefixlen != 32:
        sys.exit("FEJL: --client skal være enkelte adresser, ikke et net")
    if n.prefixlen < 8:
        sys.exit(f"FEJL: {t} er for bredt")
    if not n.is_private:
        sys.exit(f"FEJL: {t} er ikke en privat adresse")
    out.append(str(n.network_address) if n.prefixlen == 32 else str(n))
if not out:
    sys.exit("FEJL: ingen adresser")
print(",".join(out))
PY
}
CLIENT=$(nets client "$CLIENT"); ADMIN=$(nets admin "$ADMIN")

# Luk ikke den ude, der sidder ved tastaturet: alle åbne SSH-forbindelser skal komme fra admin-nettet
SSH_PORTS=$( (sshd -T 2>/dev/null || true) | awk '$1=="port"{print $2}' | sort -un | paste -sd, ); SSH_PORTS=${SSH_PORTS:-22}
for port in ${SSH_PORTS//,/ }; do
  while read -r peer; do
    [ -n "$peer" ] || continue
    python3 -I -c 'import ipaddress as i,sys
a=i.ip_address(sys.argv[1]); a=getattr(a,"ipv4_mapped",None) or a
sys.exit(not any(a in i.ip_network(n) for n in sys.argv[2].split(",")))' "$peer" "$ADMIN" \
      || die "du er logget ind med SSH fra $peer, som ikke er i --admin. Firewallen ville lukke dig ude; intet er ændret i den"
  done < <(ss -Htn state established "( sport = :$port )" | awk '{print $4}' | sed -E 's/:[0-9]+$//; s/^\[//; s/\]$//' | sort -u)
done

# ---------- 3. bruger og mapper ----------
say "3/9 Bruger og mapper"
getent passwd "$SVC_USER" >/dev/null || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
getent passwd "$MANAGE" >/dev/null || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "$MANAGE"
getent passwd "$UPLOAD" >/dev/null || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "$UPLOAD"
getent passwd llm-build >/dev/null || useradd --system --user-group --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin llm-build
install -d -m 0750 -o root -g "$SVC_USER" "$ETC"
install -d -m 0755 "$OPT" "$DATA" "$DATA/models"
install -d -m 0755 -o "$UPLOAD" -g "$UPLOAD" "$DATA/incoming"
# Menuen og scriptet selv lægges fast på maskinen, så senere ændringer ikke afhænger af mappen her
if [ "$HERE" != "$OPT/setup" ]; then
  install -d -m 0755 "$OPT/setup"
  install -m 0755 "$HERE"/{install.sh,build-llama.sh,prove.py,hunt.py,manage.py,action.py,upload.py,llm-menu,llm-update} "$OPT/setup/"
  install -m 0644 "$HERE"/{VERSION,REPO,release.pub} "$OPT/setup/"
  install -m 0755 "$HERE/llm-menu" "$HERE/llm-update" /usr/local/sbin/
fi
# Et skift gemmes først, når den nye model er på disken: bliver hentningen afbrudt, skifter den næste ændring ikke uden at være bedt om det
save_conf() {
  printf 'CLIENT=%s\nADMIN=%s\nMODEL=%s\nPORT=%s\n' "$CLIENT" "$ADMIN" "$1" "$PORT" > "$ETC/install.conf"
  chmod 0600 "$ETC/install.conf"
}
OLD_MODEL=$(saved MODEL)
save_conf "${OLD_MODEL:-$MODEL}"

# ---------- 4. firewall ----------
say "4/9 Firewall"
# Egen tabel, så andre tabeller på maskinen ikke røres
cat > "$ETC/firewall.nft" <<NFT
# Skrevet af install.sh; ret dér
table inet llm_server
delete table inet llm_server
table inet llm_server {
  chain input {
    type filter hook input priority filter; policy drop;
    iif lo accept
    ct state established,related accept
    ct state invalid drop
    meta l4proto { icmp, ipv6-icmp } limit rate 20/second accept
    ip saddr { ${ADMIN//,/, } } tcp dport { ${SSH_PORTS//,/, } } accept
    ip saddr { ${CLIENT//,/, } } tcp dport { $PORT, $MANAGE_PORT } accept
    ip saddr { ${ADMIN//,/, } } tcp dport $UPLOAD_PORT accept
  }
  chain forward { type filter hook forward priority filter; policy drop; }
  chain output {
    type filter hook output priority filter; policy accept;
    oif lo accept
    # Modellen svarer kun; den må ikke selv åbne forbindelser
    meta skuid "$SVC_USER" ct state established,related accept
    meta skuid "$SVC_USER" counter drop
    meta skuid "$MANAGE" ct state established,related accept
    meta skuid "$MANAGE" counter drop
    meta skuid "$UPLOAD" ct state established,related accept
    meta skuid "$UPLOAD" counter drop
  }
}
NFT
nft -c -f "$ETC/firewall.nft" || die "firewall-reglerne blev ikke godkendt; intet er ændret i firewallen"
[ -f /etc/nftables.conf ] || printf '#!/usr/sbin/nft -f\nflush ruleset\n' > /etc/nftables.conf
grep -qxF "include \"$ETC/firewall.nft\"" /etc/nftables.conf || {
  cp -n /etc/nftables.conf /etc/nftables.conf.before-llm-server
  printf '\ninclude "%s/firewall.nft"\n' "$ETC" >> /etc/nftables.conf; }
nft -f "$ETC/firewall.nft"
systemctl enable -q nftables.service

# ---------- 5. llama.cpp ----------
say "5/9 llama.cpp"
if [ -x "$DEST/llama-server" ]; then
  echo "allerede bygget"
else
  echo "bygger (nogle minutter)"
  BUILD=$(mktemp -d /var/tmp/llm-build.XXXXXX); chown llm-build: "$BUILD"
  trap 'rm -rf -- "$BUILD"' EXIT
  install -m 0755 "$HERE/build-llama.sh" "$BUILD/build-llama.sh"
  (cd "$BUILD" && setpriv --reuid llm-build --regid llm-build --clear-groups --no-new-privs env HOME="$BUILD" \
    bash "$BUILD/build-llama.sh" "$BUILD" "$AVX2" "$FMA" "$BMI2" "$F16C")
  install -d -m 0755 "$DEST"
  install -m 0755 "$BUILD/out/bin/llama-server" "$DEST/llama-server.new"
  "$DEST/llama-server.new" --version </dev/null || die "det byggede program kan ikke køre på denne CPU"
  mv "$DEST/llama-server.new" "$DEST/llama-server"
  rm -rf -- "$BUILD"; trap - EXIT
fi

# ---------- 6. modellen ----------
say "6/9 Henter modellen ($(((M_SIZE + 500000000) / 1000000000)) GB)"
if [ "$MISSING" = 0 ]; then
  echo "allerede hentet og kontrolleret"
else
  if [ "$FREE" -lt "$NEED" ]; then
    # Tjenesten holder den gamle fil åben, så pladsen bliver først ledig, når den er stoppet
    systemctl stop "$SVC.service" 2>/dev/null || true
    others | while read -r f _; do echo "sletter $f for at få plads"; rm -f -- "$DATA/models/$f"; done
    save_conf "$MODEL"          # den gamle model findes ikke længere
  fi
  while read -r F SIZE SHA; do
    [ ! -f "$DATA/models/$F" ] || continue
    PART=$DATA/models/$F.part
    if [ ! -f "$PART" ] || [ "$(stat -c %s "$PART")" -lt "$SIZE" ]; then
      echo "henter $F"
      curl -fL --proto '=https' --proto-redir '=https' --connect-timeout 30 --speed-limit 1000 --speed-time 300 --retry 5 --retry-delay 5 -C - -sS -o "$PART" "https://huggingface.co/$M_REPO/resolve/$M_REV/$F" </dev/null \
        || die "modellen kunne ikke hentes. Kør scriptet igen: det fortsætter, hvor det slap"
    fi
    echo "$SHA  $PART" | sha256sum -c --status || { rm -f -- "$PART"; die "modellens kontrolsum passer ikke; filen er slettet. Kør scriptet igen"; }
    chmod 0644 "$PART"; mv "$PART" "$DATA/models/$F"
  done <<<"$M_PARTS"
  echo "kontrolsummen passer"
fi

save_conf "$MODEL"

# ---------- 7. nøgle og certifikat ----------
say "7/9 API-nøgle og certifikat"
if [ "$NEW_KEY" = 1 ] || [ ! -s "$ETC/api-key" ]; then
  (umask 077; openssl rand -hex 32 > "$ETC/api-key.new")
  chown root:"$SVC_USER" "$ETC/api-key.new"; chmod 0640 "$ETC/api-key.new"; mv "$ETC/api-key.new" "$ETC/api-key"
  echo "ny API-nøgle lavet"
fi
# Administrationsnøglen læses kun af systemd (LoadCredential), derfor root alene
if [ "$NEW_MANAGE" = 1 ] || [ ! -s "$ETC/manage-key" ]; then
  (umask 077; openssl rand -hex 32 > "$ETC/manage-key.new")
  chmod 0600 "$ETC/manage-key.new"; mv "$ETC/manage-key.new" "$ETC/manage-key"
  echo "ny administrationsnøgle lavet"
fi
if [ "$NEW_CERT" = 1 ] || [ ! -s "$ETC/cert.pem" ] || [ ! -s "$ETC/key.pem" ]; then
  SAN="DNS:$(hostname),DNS:localhost,IP:127.0.0.1"
  for ip in $(ip -4 -o addr show scope global | awk '{sub(/\/.*/,"",$4); print $4}'); do SAN+=",IP:$ip"; done
  (umask 077; openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 -subj "/CN=$(hostname)" \
    -addext "subjectAltName=$SAN" -keyout "$ETC/key.pem.new" -out "$ETC/cert.pem.new" 2>/dev/null)
  chown root:"$SVC_USER" "$ETC/key.pem.new"; chmod 0640 "$ETC/key.pem.new"; chmod 0644 "$ETC/cert.pem.new"
  mv "$ETC/key.pem.new" "$ETC/key.pem"; mv "$ETC/cert.pem.new" "$ETC/cert.pem"
  echo "nyt certifikat lavet (10 år)"
fi

# ---------- 8. tjeneste ----------
say "8/9 Tjeneste"
cat > /etc/systemd/system/$SVC.service <<UNIT
# Skrevet af install.sh; ret dér
[Unit]
Description=Lokal LLM-server (llama.cpp, $M_NAME)
After=network-online.target nftables.service
Wants=network-online.target

[Service]
User=$SVC_USER
Group=$SVC_USER
ExecStart=$DEST/llama-server --model $DATA/models/$M_FILE --alias $M_NAME --host 0.0.0.0 --port $PORT \\
  --api-key-file $ETC/api-key --ssl-key-file $ETC/key.pem --ssl-cert-file $ETC/cert.pem \\
  --offline --no-ui --no-slots --parallel 1 --ctx-size $CTX --threads $(nproc) --cache-ram 1024 --reasoning off --load-mode mmap+mlock
Restart=on-failure
RestartSec=10
TimeoutStartSec=15min
LimitMEMLOCK=infinity
UMask=0077
# Kun proxyen og maskinen selv kan nå tjenesten, og den kan ikke selv nå andre
IPAddressDeny=any
IPAddressAllow=localhost ${CLIENT//,/ }
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectProc=invisible
ProtectClock=yes
ProtectHostname=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged
SystemCallFilter=mlock mlock2 mlockall

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/$MANAGE.service <<UNIT
# Skrevet af install.sh; ret dér
[Unit]
Description=LLM-serverens administrationstjeneste (status til proxyen)
After=network-online.target nftables.service
Wants=network-online.target

[Service]
User=$MANAGE
Group=$MANAGE
ExecStart=/usr/bin/python3 -I $OPT/setup/manage.py --port $MANAGE_PORT --api-port $PORT
# Her lægges en bestilling; det eneste sted, tjenesten kan skrive
RuntimeDirectory=$MANAGE
RuntimeDirectoryMode=0750
RuntimeDirectoryPreserve=yes
LoadCredential=key:$ETC/manage-key
LoadCredential=cert.pem:$ETC/cert.pem
LoadCredential=tls.key:$ETC/key.pem
Restart=on-failure
RestartSec=10
MemoryMax=128M
TasksMax=32
UMask=0077
# Kun proxyen og maskinen selv kan nå tjenesten, og den kan ikke selv nå andre
IPAddressDeny=any
IPAddressAllow=localhost ${CLIENT//,/ }
RestrictAddressFamilies=AF_INET AF_UNIX
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectProc=invisible
ProtectClock=yes
ProtectHostname=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged

[Install]
WantedBy=multi-user.target
UNIT

cat > /etc/systemd/system/$UPLOAD.service <<UNIT
# Skrevet af install.sh; ret dér
[Unit]
Description=Upload af modelfiler fra admin-nettet (med billet fra ProxyADM)
After=network-online.target nftables.service
Wants=network-online.target

[Service]
User=$UPLOAD
Group=$UPLOAD
# Læser billettens kontrolsum i administrationstjenestens mappe
SupplementaryGroups=$MANAGE
ExecStart=/usr/bin/python3 -I $OPT/setup/upload.py --port $UPLOAD_PORT
RuntimeDirectory=$UPLOAD
RuntimeDirectoryMode=0750
RuntimeDirectoryPreserve=yes
ReadWritePaths=$DATA/incoming
LoadCredential=cert.pem:$ETC/cert.pem
LoadCredential=tls.key:$ETC/key.pem
Restart=on-failure
RestartSec=10
TasksMax=32
UMask=0077
# Kun admin-nettet kan nå tjenesten, og den kan ikke selv åbne forbindelser
IPAddressDeny=any
IPAddressAllow=localhost ${ADMIN//,/ }
RestrictAddressFamilies=AF_INET AF_UNIX
NoNewPrivileges=yes
CapabilityBoundingSet=
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectProc=invisible
ProtectClock=yes
ProtectHostname=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@privileged

[Install]
WantedBy=multi-user.target
UNIT

# Bestillinger fra portalen: root kontrollerer dem igen og udfører dem (action.py). Enheden må ikke genstartes herfra: det kan være den, der kører os
install -d -m 0755 /var/lib/llm-server-action
cat > /etc/systemd/system/llm-action.path <<UNIT
# Skrevet af install.sh; ret dér
[Unit]
Description=Venter på en bestilling til LLM-serveren

[Path]
PathExists=/run/$MANAGE/request.json
PathExists=/run/$UPLOAD/request.json
Unit=llm-action.service

[Install]
WantedBy=multi-user.target
UNIT
cat > /etc/systemd/system/llm-action.service <<UNIT
# Skrevet af install.sh; ret dér
[Unit]
Description=Udfører en bestilling: hent, upload, brug eller slet en model

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 -I $OPT/setup/action.py
TimeoutStartSec=24h
UMask=0022
UNIT

systemctl daemon-reload
systemctl enable -q llm-action.path
systemctl start llm-action.path
systemctl enable -q "$MANAGE.service"
systemctl restart "$MANAGE.service"
sleep 2
systemctl is-active -q "$MANAGE.service" || { journalctl -u "$MANAGE" -n 20 --no-pager -o cat; die "administrationstjenesten kunne ikke starte"; }
systemctl enable -q "$UPLOAD.service"
# Et modelskift kører dette script; en upload i gang må ikke afbrydes af det, så tjenesten genstartes kun, når noget for den er ændret
STAMP=$(cat "/etc/systemd/system/$UPLOAD.service" "$OPT"/setup/{upload,manage,action}.py "$ETC"/{cert,key}.pem | sha256sum | cut -d' ' -f1)
if [ "$STAMP" != "$(cat "$ETC/upload.stamp" 2>/dev/null)" ] || ! systemctl is-active -q "$UPLOAD.service"; then
  systemctl restart "$UPLOAD.service"
  sleep 2
fi
systemctl is-active -q "$UPLOAD.service" || { journalctl -u "$UPLOAD" -n 20 --no-pager -o cat; die "upload-tjenesten kunne ikke starte"; }
echo "$STAMP" > "$ETC/upload.stamp"
systemctl enable -q "$SVC.service"
systemctl reset-failed "$SVC.service" 2>/dev/null || true
systemctl restart "$SVC.service"
# En forkert indstilling eller manglende rettighed viser sig med det samme; vent ikke et kvarter på den
for _ in 1 2 3 4 5; do
  sleep 2
  systemctl is-active -q "$SVC.service" || { journalctl -u "$SVC" -n 20 --no-pager -o cat; systemctl stop "$SVC.service"; die "tjenesten kunne ikke starte"; }
done

# ---------- 9. prøve ----------
say "9/9 Prøver serveren (modellen indlæses først)"
python3 -I "$HERE/prove.py" --quick --url "https://127.0.0.1:$PORT" --key-file "$ETC/api-key" --ca "$ETC/cert.pem" \
  || { journalctl -u "$SVC" -n 20 --no-pager -o cat; die "serveren svarede ikke, som den skal"; }

cat <<TXT

Færdig. Til opsætningen i ProxyADM:
  Adresse:      $(ip -4 -o addr show scope global | awk '{sub(/\/.*/,"",$4); print $4}' | paste -sd' ')   port $PORT
  Model:        $M_NAME
  Certifikat:   $(openssl x509 -in "$ETC/cert.pem" -noout -fingerprint -sha256 | cut -d= -f2)
  API-nøgle:    vises i menuen:  sudo llm-menu
  Administration: port $MANAGE_PORT; nøglen vises samme sted
TXT
