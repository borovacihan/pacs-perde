# Local and shared access

PACS Perde defaults to unauthenticated use on the same machine at [the local dashboard](http://127.0.0.1:8000/dashboard/). Use that mode for a trusted workstation or a development container with a loopback-only host port. The dashboard and API use the same origin. Serve browser integrations from that same origin.

## Opt in to shared access

Use a TLS-terminating reverse proxy on a controlled network. The proxy is the only component that should accept client connections. Keep the PACS Perde upstream listener on loopback or a dedicated private network accessible only to the proxy. Keep Orthanc HTTP and DICOM services private as well. For the integrated Compose setup, the PACS Perde host port remains bound to loopback even though its container listens on all container interfaces.

Set these variables in the PACS Perde process environment and restart it.

| Variable | Example or requirement |
| --- | --- |
| `PACS_SHARED_MODE` | `true` |
| `PACS_SHARED_ORIGIN` | `https://review.example.org`, with the external port if it is nonstandard. Use the origin alone without a trailing slash. |
| `PACS_SHARED_USER` | An operator name using ASCII letters, numbers, periods, underscores, hyphens, or `@`. |
| `PACS_SHARED_PASSWORD_FILE` | Path to a protected UTF-8 file in the app process or container. Use a unique random password of 20 to 256 printable ASCII characters without spaces. |
| `PACS_SHARED_PASSWORD` | Alternative to the file setting. Pass the secret privately through the process environment. |
| `PACS_TRUSTED_PROXY_IPS` | Comma-separated socket peer IP addresses of the immediate reverse proxies. For a proxy reaching a native or host-networked upstream on IPv4 loopback, set `127.0.0.1`. For a bridged container, use the immediate peer IP as seen by that container. |

Both Compose files accept these environment variables. To use a password file with Compose, mount the file read-only into the PACS Perde service, then set `PACS_SHARED_PASSWORD_FILE` to the path inside that container.

Configure the reverse proxy to forward requests only for the configured HTTPS origin. Preserve the original `Host` header including any external port and forward `Authorization`. Replace every incoming `X-Forwarded-Proto` value with the single value `https` and strip other forwarded headers before sending upstream. Ensure any plain HTTP listener redirects directly to TLS without forwarding credentials or requests to PACS Perde. Use `python run_server.py` for the upstream process so Uvicorn preserves the immediate socket peer for the proxy allowlist.

For NGINX on the same host as a loopback upstream, use these directives inside the TLS server's location block. Retain the proxy's TLS certificate configuration and restrict access and authentication attempt rates at the proxy.

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $http_host;
    proxy_set_header Authorization $http_authorization;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-Host "";
    proxy_set_header X-Forwarded-For "";
    proxy_set_header Forwarded "";
    access_log off;
}
```

Shared mode requires HTTP Basic authentication for the dashboard, previews, jobs, exports, modality actions, API documentation and service health. The browser prompts for the configured credentials after opening `/dashboard/` over HTTPS. The app has one operator identity with access to all functions, including unmasked previews and source study metadata. Use it with trusted operators. Enforce per-user identity, revocation, and access policies at your gateway when needed. Close the private browser session when finished and rotate the shared secret when an operator leaves.

The container uses a minimal loopback-only process probe at `/health/live`. Use authenticated `/health` over HTTPS for dependency health. Ensure the proxy and surrounding infrastructure do not log authorization headers or store request bodies, image responses, or export archives. PACS Perde publishes `Cache-Control: no-store` on its HTTP responses.

## OCR data and upgrades

PACS Perde uses recognized text in memory to classify regions during masking and validation. Recognition text has zero persistent retention. Review shows the location, reason and confidence and lets operators inspect or adjust each region on the controlled preview. The legacy `detectedText` response field is always null.

On the first start after upgrading, PACS Perde removes historical recognition text and potentially identifying failure details from the SQLite database. The update retains job state, the audit timeline and the detection geometry. Start the new version with exclusive access to the runtime database. Treat pre-upgrade database copies, exports, logs and backups as potentially identifying, following your site's retention and disposal policies.

Use synthetic or appropriately governed research images for verification. Access controls and OCR minimization alone do not authorize clinical use.
