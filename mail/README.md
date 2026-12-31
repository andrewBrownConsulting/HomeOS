# HomeOS Mail

Your mail over IMAP and SMTP, from Gmail or any other provider: read, search, reply, archive. The mail itself stays with the provider.

- Start here: `MAIL_USER=... MAIL_PASSWORD=... docker compose up -d`, then http://localhost:3900. Better, put them in a file named `.env`, which git ignores
- Test: `python3 test.py`, and with `BASE_PATH=/mail`. It uses a stand-in mail server on this computer and never a real one. It needs `openssl`
- `homeos.json` describes the app to the shared server; it needs `PUBLIC_HOST` there, and the login in front

## Settings

On the shared site, connect an account under Settings on the front page: it is tried first, then kept in this app's volume. For more accounts, or without
the front page, use the environment: on the shared server `server/private/mail.env`, never this folder's files.

| Setting | What it is |
| --- | --- |
| `MAIL_USER` | The email address |
| `MAIL_PASSWORD` | An app password. For Gmail: Google account, Security, 2-Step Verification, App passwords |
| `MAIL_IMAP`, `MAIL_SMTP` | Only for other providers. Without them `imap.gmail.com:993` and `smtp.gmail.com:465`. Port 587 also works for sending |
| the same ending in `_2` or `_3` | More accounts |
| `KEEP_DAYS`, `KEEP_MOST` | How much is kept here for each account: 90 days, and at most 5000 messages |

Connections are always encrypted, and the server's certificate is checked before the password is sent.

## What an app password can do

Everything with your mail: read all of it, send as you and delete it, without your second step. It can't change your Google password or
open your other Google things. This app uses it only for what is on the page. If the server is ever lost or broken into, delete the app
password in your Google account: it stops working at once. Changing your Google password also ends all app passwords.

## What is stored

- One SQLite file in the volume: headers, the text and the names of attachments of the newest mail, so that the list and search are quick.
  **The server's backup has it too.** No password is in it.
- An account from Settings, with its app password, in `account.json` in the same volume. So the encrypted backup has that too
- Attachments, HTML and older mail are fetched when you open them and not kept, except the text of older mail that a search found: a week
- What you write stays in that browser until it is sent
- Taking mail in never marks it as read. Opening it on this page does

## How it stays safe

- HTML mail is written anew by the server from a short list of allowed tags, and shown in a frame that can't run scripts or load anything
- Pictures from the web wait for "Show pictures". Then this server fetches them, so the sender doesn't see your address, and only from the
  open internet, up to 5 MB each. The sender can still tell that the message was opened
- Behind each link stands where it really goes, unless its words are plainly that address, with a warning when they name another one
- A message that you send has a number, and the same number is never sent twice. If the line breaks at the very end, the page says that
  nobody knows whether it went, and leaves it to you

## Stopping it

`docker compose down` stops it, and with `-v` also deletes what it kept. Nothing changes in your mailbox. Then delete the app password. On the
shared server, take it out of `settings.json` first (see "To remove an app" in `server/README.md`). Old backups keep its file until they expire.
