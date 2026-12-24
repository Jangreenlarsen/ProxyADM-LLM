#!/bin/bash
# Sidste trin i installationen fra ISO'en. Kører i det nye system (chroot, uden systemd): installerer pakkerne fra ISO'en
# og gør klar til første start, hvor firstboot.sh henter modellen og kører install.sh.
set -euo pipefail
exec > >(tee -a /var/log/llm-image.log) 2>&1
IMG=/opt/llm-image
export DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8
say() { echo "== $1"; printf '\r\n  LLM-server: %s ...\r\n' "$1" 2>/dev/null > /dev/tty1 || true; }

say "installerer pakkerne fra ISO'en"
printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d
chmod 0755 /usr/sbin/policy-rc.d
trap 'rm -f /usr/sbin/policy-rc.d' EXIT
rm -f /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources
# Mappen er kopieret fra ISO'en; byggescriptet har kontrolleret hver pakke mod Debians underskrevne liste
echo "deb [trusted=yes] file:$IMG/repo ./" > /etc/apt/sources.list
apt-get update
apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold full-upgrade
mapfile -t PKGS < <(grep -vE '^\s*(#|$)' "$IMG/packages.txt")
apt-get install -y --no-install-recommends -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold "${PKGS[@]}"
cat > /etc/apt/sources.list <<'SOURCES'
deb http://deb.debian.org/debian trixie main non-free-firmware
deb http://deb.debian.org/debian trixie-updates main non-free-firmware
deb http://security.debian.org/debian-security trixie-security main non-free-firmware
SOURCES
rm -rf "$IMG/repo" /var/lib/apt/lists/*
apt-get clean

say "gør klar til første start"
usermod -aG sudo llmadmin
chown -R root:root "$IMG"
chmod -R u=rwX,go=rX "$IMG"
install -d -m 0755 /opt/llm-server
cp -r "$IMG/llama/." /opt/llm-server/
chmod 0755 /opt/llm-server/*/llama-server
rm -rf "$IMG/llama"
install -m 0644 "$IMG/llm-firstboot.service" /etc/systemd/system/llm-firstboot.service
systemctl enable llm-firstboot.service ssh.service
install -m 0644 "$IMG/llm-menu.sh" /etc/profile.d/llm-menu.sh
mkdir -p /etc/issue.d
printf '\nLLM-serveren gøres klar ...\n\n' > /etc/issue.d/llm.issue
say "færdig; genstarter"
