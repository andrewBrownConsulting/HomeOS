# HomeOS

Everything that runs the house, as one repo of sub-repos (git submodules).

| Folder | What it is | Runs on |
|---|---|---|
| `home-assistant/` | Home Assistant config + local add-ons | HA VM (192.168.1.216) |
| `home-music/` | Home Music + Navidrome + slskd, one Docker package | ubuntu-server (192.168.1.158) |
| `tv-ready/` | HA add-on that converts media for the Philips TV | HA VM |

Clone with everything:

    git clone --recurse-submodules git@github.com:andrewBrownConsulting/HomeOS.git

Pull the latest of every sub-repo:

    git submodule update --remote --merge
