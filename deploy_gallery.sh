#!/bin/bash
# deploy_gallery.sh
#
# Serve the simpleGraphy photo gallery over HTTPS on a subdomain of your
# own domain, using nginx + Let's Encrypt (certbot). Set DOMAIN via env
# var or the defaults below.
#
# GENERIC TEMPLATE - never verified against a live box. The project's actual
# gallery server runs APACHE (nginx installed but disabled there), so treat
# this as a starting point for an nginx deployment, not documentation of how
# the sites are served.
#
# The gallery is a static site (index.html + .thumbs/ + .lr/ + subdirs) and is
# NOT in git (galleries/ is gitignored), so transfer it to the server first:
#
#     # local machine, after generating the gallery:
#     python generate_gallery.py galleries/
#     scp -r galleries/ <user>@<server>:~/gallery-staging/
#
#     # then on the server:
#     SRC_DIR=~/gallery-staging ./deploy_gallery.sh
#
# Prerequisites on the server:
#   - nginx + certbot installed (sudo apt install nginx certbot rsync)
#   - DNS A/AAAA record for <SUBDOMAIN>.<your-domain> -> this server's IP
#   - ports 80 and 443 open
#
# Usage:
#   ./deploy_gallery.sh                     deploy to gallery.example.com
#   SUBDOMAIN=photos ./deploy_gallery.sh    deploy to photos.example.com
#   ./deploy_gallery.sh --dry-run           show actions, change nothing
#   ./deploy_gallery.sh --help              help

set -euo pipefail

# ---- Configuration (override via env vars) ---------------------------------
SUBDOMAIN="${SUBDOMAIN:-gallery}"
DOMAIN="${DOMAIN:-example.com}"
FULL_DOMAIN="${SUBDOMAIN}.${DOMAIN}"
SRC_DIR="${SRC_DIR:-$(cd "$(dirname "$0")" && pwd)/galleries}"
WEB_ROOT="${WEB_ROOT:-/var/www/html/${SUBDOMAIN}}"
CERT_EMAIL="${CERT_EMAIL:-admin@${DOMAIN}}"
NGINX_CONF="/etc/nginx/sites-available/${SUBDOMAIN}"
NGINX_ENABLED="/etc/nginx/sites-enabled/${SUBDOMAIN}"
CERTBOT_WELLKNOWN="/var/www/certbot"
DEPLOY_USER="$(whoami)"
SHARED_GROUP="www-data"

# ---- Args -------------------------------------------------------------------
DRY_RUN=0
usage() {
  cat <<EOF
deploy_gallery.sh - serve the simpleGraphy gallery over HTTPS on ${DOMAIN}

Usage:
  ./deploy_gallery.sh                     deploy to ${SUBDOMAIN}.${DOMAIN}
  SUBDOMAIN=photos ./deploy_gallery.sh    deploy to photos.${DOMAIN}
  ./deploy_gallery.sh --dry-run           show what would happen, change nothing
  ./deploy_gallery.sh --help              this help

Env overrides: SUBDOMAIN, DOMAIN, SRC_DIR, WEB_ROOT, CERT_EMAIL
EOF
}
for arg in "$@"; do
  case "$arg" in
    --dry-run|--DRY_RUN) DRY_RUN=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: unknown argument: $arg" >&2; usage; exit 1 ;;
  esac
done

# run a sudo command, or just print it in dry-run mode
srun() { if [ "$DRY_RUN" = 1 ]; then echo "  [dry-run] sudo $*"; else sudo "$@"; fi; }

echo "=== Deploying gallery to https://${FULL_DOMAIN} ==="
echo "Source:   $SRC_DIR"
echo "Web root: $WEB_ROOT"
echo "Mode:     $([ "$DRY_RUN" = 1 ] && echo DRY-RUN || echo LIVE)"
echo ""

# 0. Sanity checks
if [ ! -d "$SRC_DIR" ]; then
  echo "ERROR: gallery source '$SRC_DIR' not found."
  echo "Transfer the gallery to the server first (see header), or set SRC_DIR."
  exit 1
fi
if [ ! -f "$SRC_DIR/index.html" ]; then
  echo "ERROR: '$SRC_DIR/index.html' not found."
  echo "Run 'python generate_gallery.py galleries/' first, or point SRC_DIR at the gallery."
  exit 1
fi

# 1. Copy gallery to web root
echo "[1/4] Copying gallery to $WEB_ROOT ..."
srun mkdir -p "$WEB_ROOT"
# Give the deploy user ownership of the top dir so rsync (run as that user) can write.
srun chown "${DEPLOY_USER}:${SHARED_GROUP}" "$WEB_ROOT"
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] rsync -a --delete $SRC_DIR/ $WEB_ROOT/   (skipped if source == web root)"
  echo "  [dry-run] sudo chown -R $DEPLOY_USER:$SHARED_GROUP $WEB_ROOT"
  echo "  [dry-run] find $WEB_ROOT -type d -exec chmod 755 {} +"
  echo "  [dry-run] chmod 644 on index.html + .thumbs/ + .lr/ only (generated assets)"
else
  if ! command -v rsync &>/dev/null; then
    echo "ERROR: rsync not installed. Install it: sudo apt install rsync"
    exit 1
  fi
  SRC_ABS="$(cd "$SRC_DIR" && pwd)"
  WEB_ABS="$(cd "$WEB_ROOT" && pwd)"
  if [ "$SRC_ABS" = "$WEB_ABS" ]; then
    echo "  Source and web root are the same directory — serving in place, skipping copy."
  elif [ "${ALLOW_DELETE:-0}" = 1 ]; then
    rsync -a --delete "$SRC_DIR/" "$WEB_ROOT/"
  else
    # --delete wipes anything in the web root that is not in the source; a
    # mistyped SRC_DIR would silently destroy the site. Opt-in only
    # (ALLOW_DELETE=1), 2026-12-15 audit.
    echo "  NOTE: syncing WITHOUT --delete (set ALLOW_DELETE=1 to mirror-delete)"
    rsync -a "$SRC_DIR/" "$WEB_ROOT/"
  fi
  # Fix ownership and permissions (standard shared deploy): deploy user owns, www-data group reads.
  # chmod is scoped to GENERATED assets - directories and the files the gallery
  # tool writes - so source photos under the web root keep their own modes
  # (blanket 644 over everything, the old behaviour, also rewrote user data).
  srun chown -R "${DEPLOY_USER}:${SHARED_GROUP}" "$WEB_ROOT"
  find "$WEB_ROOT" -type d -exec chmod 755 {} +
  find "$WEB_ROOT" -type f \( -name 'index.html' -o -path '*/.thumbs/*' -o -path '*/.lr/*' \) -exec chmod 644 {} +
fi
echo "  Done."

# 2. Write nginx config
echo "[2/4] Writing nginx config to $NGINX_CONF ..."
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] would write nginx config for $FULL_DOMAIN (HTTP->HTTPS + ACME + static root $WEB_ROOT)"
else
  # Choose the http2 syntax for this nginx version.
  #   nginx >= 1.25.1: "http2 on;" as its own directive (new syntax)
  #   nginx <  1.25.1: "http2" appended to the listen line (old syntax)
  # nginx lives in /usr/sbin (or /usr/local/sbin), often absent from an
  # unprivileged deploy user's PATH, so augment PATH while probing.
  HTTP2_SUFFIX=" http2"
  HTTP2_DIRECTIVE=""
  if NGINX_BIN="$(PATH="$PATH:/usr/sbin:/usr/local/sbin"; command -v nginx)"; then
    NGINX_VER="$("$NGINX_BIN" -v 2>&1 | sed -n 's/.*nginx\/\([0-9][0-9.]*\).*/\1/p')"
    if [ -n "$NGINX_VER" ]; then
      MAJOR="${NGINX_VER%%.*}"
      MINOR="${NGINX_VER#*.}"; MINOR="${MINOR%%.*}"
      PATCH="${NGINX_VER#*.*.}"; [ "$PATCH" = "$NGINX_VER" ] && PATCH=0
      PATCH="${PATCH%%[!0-9]*}"
      if [ "$MAJOR" -gt 1 ] || { [ "$MAJOR" -eq 1 ] && [ "$MINOR" -gt 25 ]; } || { [ "$MAJOR" -eq 1 ] && [ "$MINOR" -eq 25 ] && [ "$PATCH" -ge 1 ]; }; then
        HTTP2_SUFFIX=""
        HTTP2_DIRECTIVE="http2 on;"
      fi
    fi
  fi

  CONF_TMP="$(mktemp)"
  cat > "$CONF_TMP" <<NGINX
server {
    listen 80;
    listen [::]:80;
    server_name ${FULL_DOMAIN};

    # Let's Encrypt certbot challenge
    location /.well-known/acme-challenge/ {
        root ${CERTBOT_WELLKNOWN};
    }

    location / {
        return 301 https://\$host\$request_uri;
    }
}

server {
    listen 443 ssl${HTTP2_SUFFIX};
    listen [::]:443 ssl${HTTP2_SUFFIX};
    ${HTTP2_DIRECTIVE}
    server_name ${FULL_DOMAIN};

    ssl_certificate /etc/letsencrypt/live/${FULL_DOMAIN}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/${FULL_DOMAIN}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    root ${WEB_ROOT};
    index index.html;

    # Cache images (mirrors galleries/.htaccess). nginx units: s m h d w M (no "month").
    location ~* \.(jpg|jpeg|png|gif|webp|heic|heif|svg)\$ {
        expires 30d;
        add_header Cache-Control "public";
    }

    location / {
        try_files \$uri \$uri/ =404;
    }
}
NGINX
  srun cp "$CONF_TMP" "$NGINX_CONF"
  rm -f "$CONF_TMP"
fi
echo "  Done."

# 3. Get/renew SSL certificate (certbot --standalone)
echo "[3/4] Getting SSL certificate for $FULL_DOMAIN ..."
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] sudo certbot certonly --standalone -d $FULL_DOMAIN --non-interactive --agree-tos --email $CERT_EMAIL --key-type ecdsa"
else
  if ! command -v certbot &>/dev/null; then
    echo "ERROR: certbot not installed. Install it: sudo apt install certbot"
    exit 1
  fi
  # --standalone binds port 80 directly, so nginx must be stopped first.
  # If you'd rather not interrupt other sites, use --webroot -w $CERTBOT_WELLKNOWN instead.
  srun systemctl stop nginx
  if sudo certbot certonly --standalone -d "$FULL_DOMAIN" --non-interactive --agree-tos --email "$CERT_EMAIL" --key-type ecdsa; then
    echo "  SSL certificate obtained/renewed."
  else
    echo "  WARNING: certbot failed (cert may already exist). Continuing..."
  fi
fi

# 4. Enable site, test, restart nginx
echo "[4/4] Enabling site, testing and restarting nginx ..."
if [ "$DRY_RUN" = 1 ]; then
  echo "  [dry-run] sudo ln -sf $NGINX_CONF $NGINX_ENABLED"
  echo "  [dry-run] sudo nginx -t && sudo systemctl restart nginx"
else
  srun ln -sf "$NGINX_CONF" "$NGINX_ENABLED"
  if sudo nginx -t; then
    srun systemctl restart nginx
    echo "  Nginx restarted."
  else
    echo "  ERROR: Nginx config test failed (output above)."
    echo "  NOTE: nginx is currently STOPPED (it was stopped for certbot). Start it: sudo systemctl start nginx"
    exit 1
  fi
fi

echo ""
echo "=== Done. Gallery live at https://${FULL_DOMAIN} ==="
echo "Verify: curl -sI https://${FULL_DOMAIN} | head"
