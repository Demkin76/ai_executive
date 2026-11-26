#!/usr/bin/env bash
# Run as root after the isolated jury instance is healthy on loopback :8181.
# Adds one virtual host; does not replace or stop other sites.
set -euo pipefail
domain=${1:?Usage: sudo bash enable-public-https.sh DOMAIN}
[[ $EUID == 0 ]] || { echo 'Run with sudo.' >&2; exit 1; }
[[ $domain =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]+$ ]] || exit 2
site=/etc/nginx/sites-available/executive-jury
enabled=/etc/nginx/sites-enabled/executive-jury
webroot=/var/www/executive-acme
curl --fail --silent http://127.0.0.1:8181/api/health >/dev/null
nginx -t
if [[ -e $site || -e $enabled || -L $enabled ]]; then
  echo 'Executive site already exists. Inspect it before re-running; nothing overwritten.' >&2
  exit 3
fi
mkdir -p "$webroot/.well-known/acme-challenge"
chmod 755 "$webroot" "$webroot/.well-known" "$webroot/.well-known/acme-challenge"
rollback() {
  rm -f "$enabled" "$site"
  nginx -t && systemctl reload nginx
}
trap rollback ERR
cat >"$site" <<EOF
server {
  listen 80;
  server_name $domain;
  location /.well-known/acme-challenge/ { root $webroot; }
  location / { return 503; }
}
EOF
ln -s "$site" "$enabled"
nginx -t
systemctl reload nginx
certbot certonly --webroot -w "$webroot" -d "$domain" --cert-name "$domain" \
  --non-interactive --agree-tos --register-unsafely-without-email
cat >"$site" <<EOF
limit_req_zone \$binary_remote_addr zone=executive_jury:10m rate=8r/s;
server {
  listen 80;
  server_name $domain;
  location /.well-known/acme-challenge/ { root $webroot; }
  location / { return 301 https://$domain\$request_uri; }
}
server {
  listen 443 ssl;
  server_name $domain;
  ssl_certificate /etc/letsencrypt/live/$domain/fullchain.pem;
  ssl_certificate_key /etc/letsencrypt/live/$domain/privkey.pem;
  ssl_protocols TLSv1.2 TLSv1.3;
  client_max_body_size 1m;
  limit_req zone=executive_jury burst=30 nodelay;
  limit_req_status 429;
  add_header Strict-Transport-Security "max-age=86400" always;
  location / {
    proxy_pass http://127.0.0.1:8181;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header X-Forwarded-For \$remote_addr;
  }
}
EOF
nginx -t
systemctl reload nginx
install -d -m 755 /etc/letsencrypt/renewal-hooks/deploy
cat >/etc/letsencrypt/renewal-hooks/deploy/executive-jury-nginx <<'EOF'
#!/bin/sh
/usr/sbin/nginx -t && /usr/bin/systemctl reload nginx
EOF
chmod 755 /etc/letsencrypt/renewal-hooks/deploy/executive-jury-nginx
systemctl enable --now certbot.timer
trap - ERR
echo "Ready: https://$domain"
