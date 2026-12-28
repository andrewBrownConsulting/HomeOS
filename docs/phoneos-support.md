# What HomeOS could do better for PhoneOS

From reading the PhoneOS app code on 28 December 2026. "New server" is the cloud server that runs `photos/`.

## First: one way in

Phone apps reach the home HomeOS with a phone key. The new server's login page is for people, so the phone can't use it yet.
It needs a Cloudflare Access service token for the phone, checked by every app. Alfred already uses one for the home AI.

## No automatic copy on the server today

| Phone app | Today | HomeOS could |
|---|---|---|
| Camera | Photos stay on the phone; HomeOS can fetch the newest ones while the phone is online | Send each photo and video by itself, and say when it is safely stored |
| Notes | Plain files on the phone; HomeOS can look at them while it is online | Sync both ways, keep old versions, edit on the web |
| Clock, Maps places | One file each on the phone | Keep a copy, so a lost or reset phone gets them back |
| Authenticator | Codes only on the phone | Keep a copy the phone encrypts first, so the server can't read it |
| Mail | Phone checks every 5 minutes | Watch the inbox and tell the phone: faster, and easier on the battery |
| Maps | Public map, search and route servers | Own maps, search and routes; private, and work offline. Needs a lot of disk |

## Already linked, could be better

| Phone app | Today | HomeOS could |
|---|---|---|
| Gallery | Shows the home Immich; doesn't upload | Point at the new photo library |
| Files | Backs up when asked | Back up chosen folders by itself, and restore a whole phone |
| Calendar, Contacts | Sync with any CalDAV or CardDAV account | Be that account, and send reminders |
| Podcasts | Home Audiobookshelf | Use the new `shelf/` engine, which is the same software, so little should change |
| Reading | Home Miniflux | Add EPUBs, with the same place on phone and web |
| Music | Home Music at home | Use the new server's copy when away or when home is down |
| Texts, calls | Home server | Search all history; keep working when home is down |
| Videos | Home mediaOS | Stay at home: big files and heavy work don't suit the small server |
| Alfred | Home AI | Stay at home: 4 GB is too small for the AI. The cloud standby could answer when home is down |

## Suggested order

1. Phone access to the new server
2. Camera upload and Gallery
3. Notes, alarms, places and codes backed up
4. Podcasts and books, then music, as their builds finish
5. Calendar and contacts
