# Chip Connectors — Discord

Scaffolded 19 Nov 2026. Signal stays the primary transport; this makes it one
of several. The connector is credential-gated — the code is here and wired,
but it needs ~10 minutes of one-time setup by the admin that cannot be done from
the Pi.

Gmail is NOT here: the 19 Nov gmail_connector.py scaffold was removed 3 Dec 2026.
Google (Gmail, Calendar, Drive) is skills/google_client.py + skills/google_tools.py
(22 Nov), authorized with scripts/google_auth.py.

## Architecture

The coordinator's `message_queue` is already transport-agnostic in practice: a
packet is `{sender, text, ts, [attachment]}` and delivery resolves the sender.
Connectors follow the same pattern as `listen()`:

- an asyncio task per transport, started in `main()` only when its credential
  exists in `.env`;
- inbound messages map a transport identity (Discord user ID, email address)
  to an existing Chip user (phone number) via the maps below — unknown
  identities are dropped, same as the Signal allowlist;
- a `channel` field on the packet routes the reply back out the same
  transport instead of Signal.

## Discord setup checklist (admin, ~10 min)

1. https://discord.com/developers/applications → New Application → "Chip".
2. Bot tab → Add Bot → enable **Message Content Intent** → copy the token.
3. Add to `.env`: `DISCORD_BOT_TOKEN=...`
4. OAuth2 → URL Generator → scope `bot`, permission `Send Messages` →
   open the URL, add the bot to your server (or just DM it).
5. Get your Discord user ID (Settings → Advanced → Developer Mode →
   right-click your name → Copy User ID) and put it in `DISCORD_USER_MAP`
   in `discord_relay.py`.
6. `venv/bin/pip install discord.py` then restart chip.service.
   Startup log will show `🎮 Discord relay online.`

## Security posture

- Discord: allowlist by user ID; everything else ignored. The bot token
  grants only what the bot can see — keep it to DMs or a private server.
- The token lives in `.env` with the existing keys — same
  plaintext-at-rest caveat as everything else until TPM LUKS happens.
