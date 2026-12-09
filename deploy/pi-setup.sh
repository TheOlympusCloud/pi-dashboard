#!/bin/sh
# One-time root setup on the Pi (see README, "Pi changes", for what and how to revert).
# Usage on the Pi: sudo sh pi-setup.sh [user]
set -eu
user=${1:-admin}
cmdline=/boot/firmware/cmdline.txt

# 1. Text console off the PiTFT: without fbcon=map/font, fbcon never binds the fbtft framebuffer.
[ -e "$cmdline.pre-dashboard" ] || cp "$cmdline" "$cmdline.pre-dashboard"
sed -i 's/ fbcon=[^ ]*//g' "$cmdline"

# 2. No autologin on tty1 (plain login prompt instead).
rm -f /etc/systemd/system/getty@tty1.service.d/autologin.conf

# 3. Start the user's services (the dashboard) at boot, without anyone logging in.
loginctl enable-linger "$user"

# 4. Unneeded services: NFS client (rpcbind listens on port 111) and cloud-init (~40 s of every boot).
systemctl disable --now rpcbind.socket rpcbind.service nfs-blkmap.service
touch /etc/cloud/cloud-init.disabled

# 5. The two libraries piwheels' Pillow lacks for WebP, the picture format many players give the Music page.
apt-get update
apt-get install -y --no-install-recommends libwebpmux3 libwebpdemux2

echo "Done. Reboot to apply the console change: sudo reboot"
