# Ledger auth design notes

Each team gets an API key. The auth middleware validates the key, attaches the
team id to the request, and applies a per-team rate limit of 50 requests per
second. The session store keeps the key fingerprint, never the raw key.
