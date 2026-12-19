# ADR 0003: A public, chat-only widget key with an origin allowlist, and per-conversation visitor tokens

## Status
Accepted (widget key and allowlist in 0.2.0; visitor tokens after 1.0.0).

## Date
2026-12-19 (recorded)

## Context
The embeddable widget runs on the tenant's own website, so whatever
credential it uses is in the page source and visible to everyone. 0.1.0
put a staff login token (JWT) in the snippet, which gave any visitor full
account access. Separately, conversation ids are sequential integers, so
an id alone identifies a conversation to anyone who guesses it.

## Decision
- **Widget key** (`wk_` + 24 random bytes, `secrets.token_urlsafe`): one
  per tenant, created, rotated and revoked by owners and admins. Only its
  SHA-256 hash is stored; the key is shown once. It is accepted only in
  the `X-Widget-Key` header and only on `POST /chat`; every other endpoint
  needs a signed-in user's JWT. `widget.js` refuses the old `data-token`.
- **Origin allowlist** per tenant (`PUT /widget-key/origins`), stored as
  canonical `scheme://host[:port]`. Browser preflights are answered only
  for origins on some tenant's allowlist, and each request's `Origin` is
  checked against the key's own tenant. `Authorization` is never allowed
  cross-origin. Pages served by the Copilot itself are always allowed.
- **Rate limits** per key + client IP and per key overall (`429` +
  `Retry-After`).
- **Visitor token** (`vt_` + 24 random bytes): returned once with the first
  reply of a widget conversation; only its SHA-256 hash is stored and it
  is compared in constant time. Continuing a widget conversation needs the
  id **and** the token; any mismatch is the same `404`.

## Alternatives considered
- **JWT in the page** (0.1.0): full account access for every visitor.
- **Short-lived tokens minted by the tenant's backend**: stronger, but
  every customer site would need server code; a public key with a narrow
  scope works with one script tag.
- **Random (UUID) conversation ids instead of a token**: would also stop
  guessing, but conversation ids are used throughout the staff API and
  admin UI; a separate secret keeps that unchanged and lets staff see
  widget conversations normally.
- **Plain hash storage vs. a slow KDF for keys**: keys are 192-bit random
  values, not passwords, so SHA-256 is enough and keeps lookups cheap.

## Consequences
- A leaked widget key can only ask questions for its tenant, from allowed
  origins in a browser, within the rate limits; rotation kills it at once.
- The origin check binds browsers only: a script outside a browser can
  send any `Origin`, so the rate limits are the real cap on abuse.
- Widget conversations created before visitor tokens can no longer be
  continued from the widget (staff can still read them); `widget.js`
  starts a new conversation when the old one is refused.
- Rate limits are in memory, so they are per process and reset on restart.
