#!/bin/bash
# Byg LLM-serverens installations-ISO. Køres som root i en Debian 13 (en container er nok):
#
#   bash image/build-iso.sh --out <mappe> [--cache <mappe>] [--unattended-test]
#
# 1. Debians netinst-ISO hentes, og kontrolsummen og Debians underskrift på den kontrolleres.
# 2. llama-server bygges fra den låste commit i to udgaver: til CPU'er med og uden AVX2/FMA.
# 3. Pakkerne i packages.txt hentes med afhængigheder fra Debian (apt kontrollerer underskrifterne) og lægges på ISO'en.
# 4. ISO'en pakkes, så den starter på både BIOS og UEFI, fra cd og fra USB. Modellen er ikke med; den hentes ved første start.
#
# --unattended-test: vælg disken selv og slet den uden at spørge. Kun til prøver i en tom VM; filen får «TEST» i navnet.
set -euo pipefail

OUT="" CACHE="" TEST=0
while (( $# )); do
  case "$1" in
    --out) OUT=${2:?}; shift 2 ;;
    --cache) CACHE=${2:?}; shift 2 ;;
    --unattended-test) TEST=1; shift ;;
    *) echo "Ukendt valg: $1" >&2; exit 2 ;;
  esac
done
die() { echo "FEJL: $*" >&2; exit 1; }
[[ -n "$OUT" ]] || die "angiv --out <mappe>"
[[ $EUID -eq 0 ]] || die "kør som root (i en container)"
[[ "$(. /etc/os-release; echo "${VERSION_CODENAME:-}")" == trixie ]] || die "byg i Debian 13 (trixie), så pakkerne passer"
SRC=$(cd "$(dirname "$0")/.." && pwd)
HERE="$SRC/image"
VERSION=$(cat "$SRC/VERSION")
[[ "$VERSION" =~ ^[0-9]+(\.[0-9]+){2}$ ]] || die "VERSION kan ikke læses"
mkdir -p "$OUT"
CACHE=${CACHE:-$(mktemp -d)}
mkdir -p "$CACHE/debs"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
export DEBIAN_FRONTEND=noninteractive

echo "== Byggeværktøj"
apt-get update -qq
apt-get install -y -qq --no-install-recommends xorriso isolinux curl ca-certificates gpgv openssl debian-keyring apt-utils git cmake ninja-build g++ libssl-dev >/dev/null

echo "== Debians netinst"
BASE=https://cdimage.debian.org/debian-cd/current/amd64/iso-cd
curl -fsSL -o "$WORK/SHA512SUMS" "$BASE/SHA512SUMS"
curl -fsSL -o "$WORK/SHA512SUMS.sign" "$BASE/SHA512SUMS.sign"
gpgv -q --keyring /usr/share/keyrings/debian-role-keys.gpg "$WORK/SHA512SUMS.sign" "$WORK/SHA512SUMS" 2>"$WORK/gpg.txt" \
  || { cat "$WORK/gpg.txt" >&2; die "Debians underskrift på kontrolsummerne kan ikke godkendes"; }
NETINST=$(awk '$2 ~ /^debian-13\.[0-9.]+-amd64-netinst\.iso$/ {print $2; exit}' "$WORK/SHA512SUMS")
[[ -n "$NETINST" ]] || die "fandt ingen Debian 13 netinst"
[[ -f "$CACHE/$NETINST" ]] || { curl -fSL --no-progress-meter -o "$CACHE/$NETINST.part" "$BASE/$NETINST"; mv "$CACHE/$NETINST.part" "$CACHE/$NETINST"; }
(cd "$CACHE" && awk -v f="$NETINST" '$2 == f' "$WORK/SHA512SUMS" | sha512sum -c - >/dev/null) || die "$NETINST har en forkert kontrolsum; slet den i cachen og prøv igen"
echo "   $NETINST (underskrift og kontrolsum i orden)"

echo "== llama-server"
for v in "OFF OFF OFF ON" "ON ON ON ON"; do
  NAME=$(bash "$SRC/build-llama.sh" --name $v)
  # Bygges om, når build-llama.sh er ændret
  BIN="$CACHE/$NAME-$(sha256sum "$SRC/build-llama.sh" | cut -c1-12)"
  if [[ ! -x "$BIN" ]]; then
    mkdir "$WORK/llama"
    bash "$SRC/build-llama.sh" "$WORK/llama" $v
    strip -o "$BIN.part" "$WORK/llama/out/bin/llama-server"; chmod 0755 "$BIN.part"; mv "$BIN.part" "$BIN"
    rm -rf "$WORK/llama"
  fi
  mkdir -p "$WORK/add/llama/$NAME"
  cp "$BIN" "$WORK/add/llama/$NAME/llama-server"
  echo "   $NAME"
done

echo "== Pakker"
# En tom pakkestatus: så hentes HELE kæden, også det, denne container selv har i forvejen, og det, netinst har i en ældre udgave
mapfile -t PKGS < <(grep -vE '^\s*(#|$)' "$HERE/packages.txt")
: > "$WORK/status"
APT=(-o "Dir::State::status=$WORK/status" -o "Dir::Cache::archives=$CACHE/debs" -o Debug::NoLocking=1 -o APT::Sandbox::User=root)
mkdir -p "$CACHE/debs/partial"
apt-get "${APT[@]}" install -y -qq --no-install-recommends --download-only "${PKGS[@]}" linux-image-amd64 grub-pc-bin grub-efi-amd64-signed shim-signed >/dev/null
mkdir -p "$WORK/add/repo" "$WORK/none/partial"
# Kun det, der hører til denne udgave (cachen kan have ældre udgaver af de samme pakker)
apt-get "${APT[@]}" install -y -qq --no-install-recommends --print-uris "${PKGS[@]}" linux-image-amd64 grub-pc-bin grub-efi-amd64-signed shim-signed \
  -o "Dir::Cache::archives=$WORK/none/" -o Acquire::ForceHash=SHA256 > "$WORK/uris"
awk '{print $2}' "$WORK/uris" > "$WORK/names"
[[ -s "$WORK/names" ]] || die "pakkelisten er tom"
while read -r name; do cp "$CACHE/debs/$name" "$WORK/add/repo/"; done < "$WORK/names"
# Cachen kan være ændret, siden apt hentede pakkerne: kontrollér hver fil mod den underskrevne pakkeliste
awk '$4 ~ /^SHA256:/ && length($4) == 71 {print substr($4, 8) "  " $2}' "$WORK/uris" > "$WORK/sums"
[[ $(wc -l < "$WORK/sums") -eq $(wc -l < "$WORK/names") ]] || die "en pakke mangler sin SHA256-kontrolsum"
(cd "$WORK/add/repo" && sha256sum --quiet -c "$WORK/sums") || die "en pakke i cachen passer ikke med Debians kontrolsum; slet cachen, og byg igen"
(cd "$WORK/add/repo" && apt-ftparchive packages . > Packages)
echo "   $(wc -l < "$WORK/names") pakker, $(du -sm "$WORK/add/repo" | cut -f1) MB"

echo "== LLM-server $VERSION"
FILES=("$SRC/install.sh" "$SRC/build-llama.sh" "$SRC/prove.py" "$SRC/hunt.py" "$SRC/manage.py" "$SRC/action.py" "$SRC/upload.py" "$SRC/llm-menu" "$SRC/README.md" "$SRC/VERSION" "$SRC/REPO" "$SRC/release.pub" "$SRC/llm-update" "$HERE"/{ask.sh,late.sh,firstboot.sh,llm-menu.sh,llm-firstboot.service,packages.txt,questions.templates,preseed.cfg})
if grep -lU $'\r' "${FILES[@]}"; then die "filerne har Windows-linjeskift; byg fra en ren udtjekning"; fi
cp "${FILES[@]}" "$WORK/add/"
if (( TEST )); then
  printf '%s\n' 'd-i partman/confirm boolean true' 'd-i partman/confirm_nooverwrite boolean true' 'd-i partman-auto/disk string /dev/vda' >> "$WORK/add/preseed.cfg"
fi

echo "== Startmenu"
mkdir -p "$WORK/iso"
xorriso -osirrox on -indev "$CACHE/$NETINST" -extract /isolinux "$WORK/iso/isolinux" -extract /boot/grub "$WORK/iso/grub" -extract /md5sum.txt "$WORK/iso/md5sum.txt" >/dev/null 2>&1
chmod -R u+w "$WORK/iso"
ARGS="auto=true priority=critical file=/cdrom/llm/preseed.cfg vga=788"
LABEL="Installer LLM-server $VERSION (sletter disken)"
cat > "$WORK/iso/isolinux/isolinux.cfg" <<CFG
default vesamenu.c32
prompt 0
timeout $(( TEST ? 10 : 0 ))
menu title LLM-server
label install
  menu label $LABEL
  menu default
  kernel /install.amd/vmlinuz
  append $ARGS initrd=/install.amd/initrd.gz --- quiet
label local
  menu label Start fra disken
  localboot 0x80
CFG
cat > "$WORK/iso/grub/grub.cfg" <<CFG
if loadfont /boot/grub/font.pf2 ; then set gfxmode=800x600; set gfxpayload=keep; insmod efi_gop; insmod efi_uga; insmod video_bochs; insmod video_cirrus; insmod gfxterm; terminal_output gfxterm; fi
set timeout=$(( TEST ? 1 : -1 ))
menuentry "$LABEL" { linux /install.amd/vmlinuz $ARGS --- quiet; initrd /install.amd/initrd.gz }
menuentry "Start fra disken" { exit }
CFG

echo "== ISO"
NAME="llm-server-$VERSION-amd64.iso"
if (( TEST )); then NAME="llm-server-$VERSION-TEST-amd64.iso"; fi
rm -f "$OUT/$NAME"
# «-boot_image any replay» genbruger Debians egen startopsætning (BIOS og UEFI, cd og USB); kun menuerne og /llm er ændret
xorriso -indev "$CACHE/$NETINST" -outdev "$OUT/$NAME" -volid LLMSERVER -padding 0 \
  -map "$WORK/add" /llm -map "$WORK/iso/isolinux/isolinux.cfg" /isolinux/isolinux.cfg -map "$WORK/iso/grub/grub.cfg" /boot/grub/grub.cfg \
  -boot_image any replay >"$WORK/xorriso.txt" 2>&1 || { tail -20 "$WORK/xorriso.txt" >&2; die "ISO'en kunne ikke pakkes"; }
(cd "$OUT" && sha256sum "$NAME" > "$NAME.sha256")
echo "== Færdig: $OUT/$NAME ($(du -m "$OUT/$NAME" | cut -f1) MB)"
