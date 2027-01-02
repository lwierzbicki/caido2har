# TODO — caido2har

Open items only. Shipped work is recorded in `CHANGELOG.md`.

## Missing features

- **Streaming conversion:** the whole export and the whole HAR are held in memory. Streaming the input array and writing entries incrementally would make very large exports practical.

## Needs a live Caido instance to settle

- **Transfer and content decoding:** confirm whether Caido stores chunked responses as wire-format framing and compressed bodies as compressed bytes, or already decoded in `raw`. The code handles both shapes conservatively (it de-chunks only when `Transfer-Encoding: chunked` is present and the framing validates, and decompresses only when the `Content-Encoding` bytes actually decode), but a live export would settle it.
- **CSV export edge cases:** CSV input follows the sample in Caido's documentation, which shows no quoted field and no request without a response. Confirm against a live CSV export how fields containing commas, quotes, or newlines are quoted, which line terminator is used, and that an unanswered request leaves its `response_*` columns empty.
- **HTTP/2 serialization:** verify how HTTP/2 conversations are serialized into `raw`.
- **CONNECT scheme — `is_tls` semantics:** the CONNECT URL scheme now derives from the tunnel target (HTTPS when the authority port is 443, with `is_tls` kept only as a fallback for TLS tunnels on non-standard ports), so a cleartext client-to-proxy hop no longer forces `http://` on a TLS target (#2). The exact meaning of `is_tls` on CONNECT rows still wants confirmation against a live export, which would let a non-443 TLS tunnel be classified without relying on the hop flag.
