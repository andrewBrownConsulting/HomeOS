# HomeOS Chat

Facebook Messenger in the phone's Texts app. This is the server half: it signs in to Messenger and keeps the conversations. Its page only signs in and out.

- Start here: `docker compose up -d`, then http://localhost:3700
- Test: `python3 test.py`, and with `BASE_PATH=/chat`. It needs Docker, and never signs in to Messenger
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front. A memory limit of `650M` fits

## How it works

- **bridge** is [mautrix-meta](https://github.com/mautrix/meta), an unofficial client. **matrix** is Conduit, which keeps what the bridge brings. **chat** (`server.py`) is the only
  door to both: it adds their passwords, and lets through only what Texts and the page need. **setup** makes those passwords once, in the volume `keys`.
- **The phone** uses `api/matrix/...` for the messages and `api/bridge/v3/...` for the account, with its own Cloudflare Access key. In its `homeos-server.json`: `"chat": "https://SITE/chat"`.
- **Everything is in three volumes**, all SQLite or plain files, and in the nightly backup.

## Good to know

- Meta may take the sign-in for something suspicious and block the account until you confirm it's you. Two-factor authentication makes that less likely. A sign-in from a data centre may stand out more.
- Encrypted chats are decrypted here, so whoever can read this server or its backups while they are open can read them.
- The password you type passes Cloudflare, like everything on this site. The cookie ways keep the password itself off it, but cookies open the account just as well.
- No calls. When Messenger changes something, a newer version in `compose.yaml` may be needed: see its [changes](https://github.com/mautrix/meta/blob/main/CHANGELOG.md).
