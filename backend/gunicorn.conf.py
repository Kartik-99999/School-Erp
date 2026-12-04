# Gunicorn config for the production backend (G06).
#
# forwarded_allow_ips="*": uvicorn must trust X-Forwarded-For so slowapi
# rate limiting (keyed by client IP) and audit log IPs see the REAL client
# instead of Caddy's address. Without this, every user shares one rate
# bucket (self-DoS) and audit IPs are all the proxy.
#
# SAFE ONLY BECAUSE the backend port is expose-only (never published — see
# deploy/docker-compose.yml and test_prod_safeguards.py): Caddy is the sole
# ingress, so no internet client can spoof X-Forwarded-For past it. If the
# backend port is ever published, restrict this to the proxy CIDR.
forwarded_allow_ips = "*"
