# Deployment and participant data

This project includes names, phone numbers, promotion entries, and verification state. `server.py` is a development server; do not expose port 8002 directly to the public internet.

## Before public launch

- Put the app behind a maintained HTTPS reverse proxy (for example, Caddy or nginx). Forward `X-Forwarded-Proto: https` so admin session cookies receive the `Secure` attribute. Redirect HTTP to HTTPS and enable HSTS at the proxy.
- Set strong, unique `ADMIN_PASSWORD` and `OTP_SECRET` values in the server environment. Keep `.env` out of source control and restrict its file permissions.
- Store `entries.sqlite3`, backups, and host volumes on encrypted storage. Encrypt backups before they leave the host and restrict access to the database and admin dashboard.
- Keep the host and Python runtime patched. Restrict inbound network access to the proxy, and monitor access and failed admin sign-in attempts.
- Confirm the promotion's actual participating outlets, redemption conditions, availability, and validity dates with the business owner before publishing those terms to customers.

The admin login limiter is in process memory and the built-in HTTP server is intended for local development. For a public multi-worker deployment, move rate limits to a shared store and run the app behind a production WSGI/ASGI server. OTP records and admin sessions are persisted in SQLite; back up that database securely.
