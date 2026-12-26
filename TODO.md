# TODO — caido2har

Open items only. Shipped work is recorded in `CHANGELOG.md`.

## Missing features

- **Multiple input files:** accept a glob or repeated `-i` and merge into a single HAR.
- **CSV export input:** Caido can also export traffic as CSV; accept it in addition to JSON.
- **Streaming conversion:** the whole export and the whole HAR are held in memory. Streaming the input array and writing entries incrementally would make very large exports practical.
- **Cookie `Max-Age`:** not mapped, because HAR 1.2 has no field for it. It could be folded into `expires` relative to the response `Date` header.

## Needs a live Caido instance to settle

- **Transfer and content decoding:** confirm whether Caido stores chunked responses as wire-format framing and compressed bodies as compressed bytes, or already decoded in `raw`. The code handles both shapes conservatively (it de-chunks only when `Transfer-Encoding: chunked` is present and the framing validates, and decompresses only when the `Content-Encoding` bytes actually decode), but a live export would settle it.
- **HTTP/2 serialization:** verify how HTTP/2 conversations are serialized into `raw`.
- **CONNECT scheme:** the CONNECT URL scheme derives from `is_tls`, which for a cleartext client-to-proxy hop yields `http://` even when the tunnel target is TLS. Needs the meaning of `is_tls` on CONNECT rows confirmed.
