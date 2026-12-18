# Privacy policy

Last updated: 18 December 2026

This policy covers Promethea, the BitTorrent client published at https://github.com/madirewolf/promethea, on every platform and in every version.

## The short version

Promethea has no accounts, ads, analytics or telemetry. The developer runs no servers for it and receives no data from it. Everything it stores stays on your computer. It talks to the internet only to do what a BitTorrent client does and what you ask it to do, and those connections are described below.

## What is stored on your computer

Promethea keeps its data in one folder:

- Windows: `%APPDATA%\Promethea`
- macOS: `~/Library/Application Support/Promethea`
- Linux: `~/.config/promethea` (or `$XDG_CONFIG_HOME/promethea`)

That folder holds your settings, the list of torrents and their resume data, RSS feeds and download rules, installed search plugins, and log files. The files you download go to the folders you choose.

The web UI password and the proxy password are stored in the settings file. The web UI password is stored only as a salted PBKDF2-SHA512 hash; the proxy password is stored as typed, because Promethea must send it to the proxy.

### Deleting your data

- Remove a torrent in the app to delete its record, and tick the option to delete its files too if you want them gone.
- Uninstalling Promethea removes the program but leaves the data folder, so a reinstall keeps your torrents. To remove everything, delete the folder listed above after uninstalling.

## Who Promethea talks to, and what they see

### Peers and trackers

Sharing data with other people is how BitTorrent works. When a torrent is active, the following parties see your IP address and listening port, and which torrents you are downloading or sharing:

- other peers in the same swarm, who also exchange file pieces with you;
- the torrent's trackers, which also receive the amounts uploaded and downloaded, a random peer ID, and a client name (`Promethea` with the libtorrent version);
- the DHT network (including its public bootstrap nodes), when DHT is on;
- peers on your local network, when Local Peer Discovery is on.

DHT, Peer Exchange and Local Peer Discovery are on by default and can be turned off in Settings. Anonymous mode, a proxy and an IP filter are also available there. Promethea does not hide your IP address; use a proxy or VPN if you need that.

### Your router

When UPnP / NAT-PMP is on (the default), Promethea asks your router to forward its listening port. This stays on your local network.

### Web seeds, links and RSS feeds

Promethea downloads from the web addresses you give it: `.torrent` links, web seeds listed in a torrent, and the RSS feeds you add. Those servers see your IP address and the request, as with any web download. RSS feeds are checked on the schedule you set.

### Search plugins

Search runs through optional plugins, which are small Python programs in the qBittorrent plugin format. None is installed by default.

- When you use the plugin manager (listing, installing or updating official plugins), Promethea downloads from the qBittorrent search-plugins repository on GitHub (`raw.githubusercontent.com`). You can also install a plugin from another address or a file you choose.
- When you search, each enabled plugin sends your search words to the site it searches. That site sees your IP address and your query and handles it under its own privacy policy.
- Plugins are written by third parties and run on your computer. Install only plugins you trust.

### The web UI

The web UI is off by default. If you turn it on, Promethea listens on the address and port you choose, and anyone who can reach that address can try to sign in. Access needs the username and a password you set in the desktop app; sign-in is refused until a password is set. Failed sign-ins are limited and the sending address is banned for a time, sessions expire, and HTTPS is available with your own certificate. Remote users can add and manage torrents but cannot read files from your computer or change the web UI's own settings. "Bypass authentication for localhost" is off by default.

The desktop window talks to the app over a private connection on `127.0.0.1` that only this computer can reach, protected by a random token.

## Children

Promethea does not collect data from anyone, including children.

## Changes

Changes to this policy are made in this file, and its history is visible in the repository. The date at the top shows the latest change.

## Contact

Questions about this policy: open an issue at https://github.com/madirewolf/promethea/issues
