#!/usr/bin/env bash
# AutoChat one-step installer (Ubuntu/Debian VPS).
#
#   1. Upload autochat.zip and your .env to the server
#   2. unzip autochat.zip -d autochat && cd autochat && cp /path/to/.env .   (if not already there)
#   3. sudo bash install.sh
#
# Safe to run again (e.g. after uploading a new version) – it updates in place.
# It keeps your existing PHP websites: it only adds a site for the domain in BASE_URL.
set -euo pipefail

APP_DIR=/opt/autochat
SERVICE=autochat
PORT=8000
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

say()  { echo -e "\n\033[1;34m==> $*\033[0m"; }
ok()   { echo -e "\033[1;32m✔ $*\033[0m"; }
die()  { echo -e "\n\033[1;31m✘ $*\033[0m\n" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run as root: sudo bash install.sh"

# ---------------------------------------------------------------- checks
say "Checking the server"
PY=$(command -v python3 || true)
[ -n "$PY" ] || die "python3 not found"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python 3.10 or newer is needed (found $("$PY" --version))."
ok "$("$PY" --version)"

[ -f "$SRC_DIR/.env" ] || [ -f "$APP_DIR/.env" ] || die "No .env file found.
   Copy your .env next to install.sh (in $SRC_DIR) and run again."

if [ -d /usr/local/cpanel ] || [ -d /usr/local/psa ] || [ -d /www/server/panel ]; then
  echo "Note: a hosting control panel (cPanel/Plesk/aaPanel) is installed. The app will still be"
  echo "installed and started; if the web-server step below can't add the site, add a reverse proxy"
  echo "for your domain to http://127.0.0.1:$PORT in the panel instead."
fi

command -v curl >/dev/null || { apt-get update -qq && apt-get install -y -qq curl; }
if ! "$PY" -c 'import venv, ensurepip' 2>/dev/null; then
  say "Installing python3-venv"
  apt-get update -qq && apt-get install -y -qq python3-venv
fi

# ---------------------------------------------------------------- copy files
say "Copying the app to $APP_DIR"
mkdir -p "$APP_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then
  # copy code, keep the server's media/ and .venv; take the new .env only if one was uploaded
  tar -C "$SRC_DIR" --exclude=.venv --exclude=media --exclude=__pycache__ -cf - . | tar -C "$APP_DIR" -xf -
fi
chmod 600 "$APP_DIR/.env"
id -u autochat >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin autochat
mkdir -p "$APP_DIR/media"
ok "Files in place"

# read settings from .env
envval() { { grep -E "^$1=" "$APP_DIR/.env" || true; } | tail -1 | cut -d= -f2- | tr -d '"' | tr -d "'" ; }
BASE_URL=$(envval BASE_URL)
DOMAIN=$(echo "$BASE_URL" | sed -E 's#^https?://##; s#/.*$##')
[ -n "$DOMAIN" ] || die "BASE_URL is empty in .env (example: BASE_URL=https://elbylab.com)"

# ---------------------------------------------------------------- python packages
say "Installing Python packages (takes a minute)"
[ -x "$APP_DIR/.venv/bin/python" ] || "$PY" -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"
ok "Packages installed"

IMAGE_MATCH=$(envval IMAGE_MATCH_ENABLED | tr '[:upper:]' '[:lower:]')
if [ "$IMAGE_MATCH" != "false" ] && [ "$IMAGE_MATCH" != "0" ]; then
  say "Installing product-photo matching (torch, ~1 GB download, takes a few minutes)"
  "$APP_DIR/.venv/bin/pip" install -q torch --index-url https://download.pytorch.org/whl/cpu
  # the desktop OpenCV build needs libGL, which servers don't have; use the headless build
  "$APP_DIR/.venv/bin/pip" uninstall -q -y opencv-python >/dev/null 2>&1 || true
  "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements-vision.txt"
  ok "Photo matching installed"
fi

# ---------------------------------------------------------------- database
say "Creating database tables"
cd "$APP_DIR"
migrate() { "$APP_DIR/.venv/bin/alembic" upgrade head; }
if ! migrate 2>/tmp/autochat-migrate.log; then
  # If MySQL runs on this server, create the database + user from DATABASE_URL and retry.
  if command -v mysql >/dev/null && mysql -e "SELECT 1" >/dev/null 2>&1; then
    echo "Database not reachable yet – creating it on the local MySQL server…"
    eval "$("$APP_DIR/.venv/bin/python" - <<'PY'
from sqlalchemy.engine import make_url
from app.config import get_settings
import shlex
u = make_url(get_settings().database_url)
for k, v in dict(DB_NAME=u.database, DB_USER=u.username, DB_PASS=u.password, DB_HOST=u.host).items():
    print(f"{k}={shlex.quote(v or '')}")
PY
)"
    case "$DB_HOST" in localhost|127.0.0.1) ;; *) cat /tmp/autochat-migrate.log; die "Can't connect to MySQL at $DB_HOST (see error above). Check DATABASE_URL in $APP_DIR/.env";; esac
    PASS_SQL=${DB_PASS//\'/\'\'}
    mysql <<SQL
CREATE DATABASE IF NOT EXISTS \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '$DB_USER'@'localhost' IDENTIFIED BY '$PASS_SQL';
CREATE USER IF NOT EXISTS '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$PASS_SQL';
ALTER USER '$DB_USER'@'localhost' IDENTIFIED BY '$PASS_SQL';
ALTER USER '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$PASS_SQL';
GRANT ALL ON \`$DB_NAME\`.* TO '$DB_USER'@'localhost';
GRANT ALL ON \`$DB_NAME\`.* TO '$DB_USER'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
    migrate || die "Database setup failed – see the error above."
  else
    cat /tmp/autochat-migrate.log
    die "Can't connect to the database (see error above).
   • If MySQL should run on this server:  apt install -y mysql-server   then run install.sh again.
   • If the database is on another server: put that host in DATABASE_URL in $APP_DIR/.env"
  fi
fi
ok "Database ready"
chown -R autochat:autochat "$APP_DIR"

if [ "$IMAGE_MATCH" != "false" ] && [ "$IMAGE_MATCH" != "0" ]; then
  say "Downloading the photo-matching model (once)"
  ( cd "$APP_DIR" && sudo -u autochat HOME="$APP_DIR" "$APP_DIR/.venv/bin/python" -c \
      'from app.services import image_match as m; assert m.available(), "vision packages failed to import: " + m._DEPS_ERROR; m._load_model()' ) \
    && ok "Photo-matching model ready" \
    || echo "Warning: could not load the photo-matching model; photos will not be matched (see the error above)."
fi

# ---------------------------------------------------------------- background service
say "Starting the app as a service"
cat > /etc/systemd/system/$SERVICE.service <<UNIT
[Unit]
Description=AutoChat Messenger auto-reply
After=network.target mysql.service mariadb.service

[Service]
User=autochat
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port $PORT --workers 2 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q $SERVICE
systemctl restart $SERVICE
for _ in $(seq 1 20); do curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null && break; sleep 1; done
curl -sf "http://127.0.0.1:$PORT/healthz" >/dev/null \
  || { journalctl -u $SERVICE -n 30 --no-pager; die "The app did not start (log above)."; }
ok "App running on 127.0.0.1:$PORT (service: $SERVICE)"

# ---------------------------------------------------------------- summary
finish() {
VERIFY=$(envval FB_VERIFY_TOKEN)
cat <<DONE

$(echo -e "\033[1;32m")AutoChat is installed.$(echo -e "\033[0m")

  Open:              https://$DOMAIN/register
  Health check:      https://$DOMAIN/healthz

  Meta app settings (developers.facebook.com):
    OAuth redirect:  https://$DOMAIN/facebook/callback
    Webhook URL:     https://$DOMAIN/webhook/messenger
    Verify token:    $VERIFY

  Useful commands:
    systemctl status $SERVICE        # is it running?
    journalctl -u $SERVICE -f        # live log
    nano $APP_DIR/.env && systemctl restart $SERVICE   # change settings
DONE
}

# ---------------------------------------------------------------- OpenLiteSpeed / CyberPanel
OLS_CONF=/usr/local/lsws/conf/vhosts/$DOMAIN/vhost.conf
if [ -f "$OLS_CONF" ]; then
  say "Connecting $DOMAIN to the app (OpenLiteSpeed / CyberPanel)"
  if grep -q "BEGIN AutoChat" "$OLS_CONF"; then
    ok "$DOMAIN already points to the app"
  else
    DOCROOT=/home/$DOMAIN/public_html
    if [ -n "$(ls -A "$DOCROOT" 2>/dev/null)" ]; then
      echo "The website folder $DOCROOT is not empty (maybe a PHP site)."
      echo "Continuing will make $DOMAIN show the AutoChat app instead (the files stay where they are)."
      read -r -p "Type 'yes' to use $DOMAIN for AutoChat: " ANSWER || ANSWER=""
      [ "$ANSWER" = yes ] || die "Stopped. Nothing on the web server was changed (the app service is running).
   To keep that site, create a subdomain website in CyberPanel (e.g. app.$DOMAIN), set BASE_URL to it, and run again."
    fi
    BAK="$OLS_CONF.bak-$(date +%Y%m%d-%H%M%S)"
    cp -a "$OLS_CONF" "$BAK"
    "$APP_DIR/.venv/bin/python" - "$OLS_CONF" "$PORT" <<'PY'
import sys
path, port = sys.argv[1], sys.argv[2]
s = open(path).read()
redirect = ("# AutoChat force https\n"
            "RewriteCond %{HTTPS} !=on\n"
            "RewriteCond %{REQUEST_URI} !^/\\.well-known/\n"
            "RewriteRule ^(.*)$ https://%{HTTP_HOST}/$1 [R=301,L]\n")
if "AutoChat force https" not in s and "<<<END_rules\n" in s:
    s = s.replace("<<<END_rules\n", "<<<END_rules\n" + redirect, 1)
s += f"""
# BEGIN AutoChat (Python app on 127.0.0.1:{port})
extprocessor autochat {{
  type                    proxy
  address                 127.0.0.1:{port}
  maxConns                100
  initTimeout             120
  retryTimeout            0
  respBuffer              0
}}

context / {{
  type                    proxy
  handler                 autochat
  addDefaultCharset       off
}}
# END AutoChat
"""
open(path, "w").write(s)
PY
    chown --reference="$BAK" "$OLS_CONF"
    /usr/local/lsws/bin/lswsctrl restart >/dev/null; sleep 4
    if curl -sfk --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/healthz" >/dev/null \
       || curl -sf -H "Host: $DOMAIN" "http://127.0.0.1/healthz" >/dev/null; then
      ok "OpenLiteSpeed now serves $DOMAIN (backup: $BAK)"
    else
      cp -a "$BAK" "$OLS_CONF"; /usr/local/lsws/bin/lswsctrl restart >/dev/null
      die "OpenLiteSpeed did not reach the app – the old config was restored."
    fi
  fi
  grep -q "^ *certFile" "$OLS_CONF" \
    || echo "No SSL certificate for $DOMAIN yet: in CyberPanel open SSL → Manage SSL → $DOMAIN → Issue SSL."
  finish
  exit 0
fi

# ---------------------------------------------------------------- web server (the one already serving PHP)
say "Connecting $DOMAIN to the app"
WEB=""
systemctl is-active -q apache2 2>/dev/null && WEB=apache
systemctl is-active -q nginx 2>/dev/null && WEB=nginx   # nginx in front wins if both run
if [ -z "$WEB" ]; then
  if ss -ltn 2>/dev/null | grep -qE '[:.]80[[:space:]]'; then
    die "Port 80 is used by a web server this script doesn't manage (e.g. LiteSpeed or a control panel).
   The app itself is running. In that web server, add a reverse proxy for $DOMAIN → http://127.0.0.1:$PORT"
  fi
  apt-get install -y -qq apache2 && WEB=apache
fi

# Is something (your PHP website?) already answering for this domain? Ask before taking it over.
if [ ! -e /etc/apache2/sites-enabled/autochat.conf ] && [ ! -e /etc/nginx/sites-enabled/autochat ]; then
  CODE=$(curl -s -o /tmp/autochat-probe.html -w '%{http_code}' -H "Host: $DOMAIN" http://127.0.0.1/ || true)
  if [ "$CODE" = 200 ] && ! grep -qiE "It works|Welcome to nginx|Apache2 .*Default Page" /tmp/autochat-probe.html; then
    echo "A website is already being served for $DOMAIN on this server (maybe your PHP site)."
    echo "Continuing will make $DOMAIN show the AutoChat app instead."
    echo "To keep that site, press Enter, set BASE_URL=https://app.$DOMAIN in .env, and run again."
    read -r -p "Type 'yes' to use $DOMAIN for AutoChat: " ANSWER || ANSWER=""
    [ "$ANSWER" = yes ] || die "Stopped. Nothing on the web server was changed (the app service is running)."
  fi
fi

conflict() { grep -rlsE "$1" "$2" 2>/dev/null | grep -v "autochat" || true; }

if [ "$WEB" = apache ]; then
  CONF=/etc/apache2/sites-available/autochat.conf
  OTHER=$(conflict "Server(Name|Alias).*[[:space:]]$DOMAIN([[:space:]]|$)" /etc/apache2/sites-enabled)
  if [ -n "$OTHER" ]; then
    die "$DOMAIN is already used by another Apache site: $OTHER
   That's probably your PHP website. Use a subdomain for the app instead, e.g.
   BASE_URL=https://app.$DOMAIN  (create its DNS A record → this server's IP), then run install.sh again."
  fi
  a2enmod -q proxy proxy_http headers rewrite >/dev/null
  cat > "$CONF" <<VHOST
<VirtualHost *:80>
    ServerName $DOMAIN
    ProxyPreserveHost On
    RequestHeader set X-Forwarded-Proto "expr=%{REQUEST_SCHEME}"
    ProxyPass / http://127.0.0.1:$PORT/
    ProxyPassReverse / http://127.0.0.1:$PORT/
    LimitRequestBody 31457280
</VirtualHost>
VHOST
  a2ensite -q autochat >/dev/null
  apache2ctl configtest && systemctl reload apache2
else
  CONF=/etc/nginx/sites-available/autochat
  OTHER=$(conflict "server_name[^;]*[[:space:]]$DOMAIN[[:space:];]" /etc/nginx/sites-enabled /etc/nginx/conf.d)
  if [ -n "$OTHER" ]; then
    die "$DOMAIN is already used by another nginx site: $OTHER
   That's probably your PHP website. Use a subdomain for the app instead, e.g.
   BASE_URL=https://app.$DOMAIN  (create its DNS A record → this server's IP), then run install.sh again."
  fi
  cat > "$CONF" <<VHOST
server {
    listen 80;
    server_name $DOMAIN;
    client_max_body_size 30m;
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
VHOST
  ln -sf "$CONF" /etc/nginx/sites-enabled/autochat
  nginx -t && systemctl reload nginx
fi
ok "$WEB now serves $DOMAIN"

# ---------------------------------------------------------------- HTTPS
say "Getting a free HTTPS certificate"
command -v certbot >/dev/null || apt-get install -y -qq certbot "python3-certbot-$WEB"
if certbot --"$WEB" -d "$DOMAIN" --non-interactive --agree-tos --register-unsafely-without-email --redirect; then
  ok "HTTPS enabled"
else
  echo "Could not get a certificate yet. Make sure $DOMAIN's DNS A record points to this server,"
  echo "then run:  certbot --$WEB -d $DOMAIN"
fi

finish
