# HomeOS

Everything that runs the house. Sub-repos are git submodules; the rest lives here directly.

| Folder | What it is | Runs on |
|---|---|---|
| `home-assistant/` | Home Assistant config + local add-ons (submodule) | HA VM (192.168.1.216) |
| `home-music/` | Home Music + Navidrome + slskd, one Docker package (submodule) | ubuntu-server (192.168.1.158) |
| `tv-ready/` | HA add-on that converts media for the Philips TV (submodule) | HA VM |
| `homelab-addons/` | explo, get_a_song, slskd add-ons | ubuntu-server |
| `podcast-host/` | PinePods (Docker, Colima) at podcasts.andrewb.site | this Mac, tunnel 99e813af → :8040 |
| `blinds/` | `tuya/` local Tuya scan, `motor-pcb/` KiCad board for the blinds motor | — |
| `backups/` | HA backups and HAOS image (not in git) | — |

Not in git: `.env` files, `podcast-host/pinepods/` (database + downloads), `backups/`.

Run PinePods:

    cd podcast-host && docker compose up -d

Clone with everything:

    git clone --recurse-submodules git@github.com:andrewBrownConsulting/HomeOS.git

Pull the latest of every sub-repo:

    git submodule update --remote --merge
