# LiveAvatar sandbox player

Separate conference display page; it does not change the Executive dashboard. It subscribes to the server-created LiveKit session without requesting camera or microphone access and never receives the integration API key.

Build: `npm --prefix scripts/avatar-player ci && npm --prefix scripts/avatar-player run build`.
Check after installing frontend dependencies: `node scripts/avatar-player/check.mjs`.

Deployment must serve the built files over HTTPS in a temporary, unguessable per-session directory. The controller supplies `session.json` with `livekit_url`, `livekit_client_token`, and a millisecond `expires_at`; these are short-lived room credentials, never an integration key. Serve with `Cache-Control: no-store` and `Referrer-Policy: no-referrer`. Restrict the page CSP to its own scripts and the LiveKit stream hosts. Remove room credentials and close the provider session after the test; a page timeout alone is not server authorization.

Start the 60-second free LiveAvatar session only after the Attendee bot has joined. The page waits at most ten minutes for that separately approved session. Expired credentials are rejected before connecting. At the end it shows the real end state; it does not restart sessions or spend credits automatically.

The standalone page is a sandbox component. Deployment, token provisioning, conference admission and actual stream playback must be checked separately before claiming an end-to-end result. The main product's authenticated profile and immutable action approvals remain required for external writes.

Remote audio tracks are played alongside the video. If the browser blocks autoplay, the page shows an explicit sound button; video playback alone is not evidence of audible speech. Audio is detached on unsubscribe, disconnect, expiry and page exit. The local browser check covers autoplay recovery and cleanup with a generated MediaStream; it does not contact providers or establish that Zoom participants hear the sound. The conference adapter must also carry the page's audio into the meeting.
