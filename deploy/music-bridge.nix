# The music bridge on hades, for the Pi dashboard's Music page (README: Music page). Import this file from hades's
# NixOS configuration, with music_bridge.py one folder up as in this repository (or change the path below), and
# switch. To undo: remove the import and switch; then delete ~/.config/music-bridge (the token).
{ pkgs, ... }:
let
  port = 8765;
in
{
  # A user service: it reads the players on your session bus, so it runs while you are logged in.
  systemd.user.services.music-bridge = {
    description = "What plays here, for the Pi dashboard";
    wantedBy = [ "default.target" ];
    # Every user with a session gets one; to start it for one user only, add:
    # unitConfig.ConditionUser = "<your user>";
    path = [ pkgs.systemd ]; # busctl
    environment.MUSIC_BRIDGE_LISTEN = "0.0.0.0:${toString port}";
    serviceConfig = {
      # Pillow sends WebP pictures as JPEG: the Pi B+ cannot decode WebP
      ExecStart = "${pkgs.python3.withPackages (ps: [ ps.pillow ])}/bin/python3 -I ${../music_bridge.py}";
      Restart = "on-failure";
      RestartSec = 10;
    };
  };
  # The Pi reads it over the LAN; every request needs the token. To open it on one interface only, use
  # networking.firewall.interfaces.<name>.allowedTCPPorts instead.
  networking.firewall.allowedTCPPorts = [ port ];
}
