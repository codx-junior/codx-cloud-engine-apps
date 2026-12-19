apt-get update
apt-get install -y docker.io curl ca-certificates openssl
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
docker network create cj-odoo >/dev/null 2>&1 || true
mkdir -p /opt/cj-odoo/config
# The config folder can be mapped to a volume/share. Reuse the generated
# credentials when they are already there so a restart/rebuild keeps talk to
# the persisted database and the saved admin password.
if [ -f /opt/cj-odoo/config/credentials.env ]; then
  # shellcheck disable=SC1091
  . /opt/cj-odoo/config/credentials.env
else
  DB_PASS=$(openssl rand -hex 16)
  ADMIN_PASS=$(openssl rand -hex 12)
  cat > /opt/cj-odoo/config/credentials.env <<EOF
DB_PASS=$DB_PASS
ADMIN_PASS=$ADMIN_PASS
EOF
  chmod 0600 /opt/cj-odoo/config/credentials.env
fi
if [ ! -f /opt/cj-odoo/config/odoo.conf ]; then
  cat > /opt/cj-odoo/config/odoo.conf <<EOF
[options]
addons_path = /mnt/extra-addons
data_dir = /var/lib/odoo
admin_passwd = $ADMIN_PASS
db_name = odoo
dbfilter = ^odoo$
proxy_mode = True
EOF
  chmod 0644 /opt/cj-odoo/config/odoo.conf
fi
docker rm -f cj-odoo-db cj-odoo >/dev/null 2>&1 || true
# Declared folders (app.json) persist important data on the host instead of
# inside Docker named volumes. If a server volume or host share is mapped to
# one of these paths, the engine mounts it before this script runs.
cj_prepare_dir() {
  image="$1"; source="$2"; target="$3"; legacy="$4"; seed="$5"
  mkdir -p "$target"
  if [ -n "$(ls -A "$target" 2>/dev/null)" ]; then return 0; fi
  if [ -n "$legacy" ] && docker volume inspect "$legacy" >/dev/null 2>&1; then
    docker run --rm --entrypoint sh -v "$legacy:/from:ro" -v "$target:/to" "$image" -c 'cp -a /from/. /to/' >/dev/null 2>&1 || true
  fi
  if [ "$seed" = "1" ] && [ -z "$(ls -A "$target" 2>/dev/null)" ]; then
    docker run --rm --entrypoint sh "$image" -c "if [ -d '$source' ]; then tar -C '$source' -cf - .; fi" 2>/dev/null | tar -C "$target" -xf - 2>/dev/null || true
  fi
}
cj_prepare_dir 'postgres:16-alpine' '/var/lib/postgresql/data' '/opt/cj-odoo/db' 'cj-odoo-db' '0'
cj_prepare_dir 'odoo:18.0' '/var/lib/odoo' '/opt/cj-odoo/data' 'cj-odoo-data' '1'

docker run -d --name cj-odoo-db --network cj-odoo --restart unless-stopped \
  -e POSTGRES_USER=odoo \
  -e POSTGRES_PASSWORD="$DB_PASS" \
  -e POSTGRES_DB=postgres \
  -v /opt/cj-odoo/db:/var/lib/postgresql/data \
  postgres:16-alpine
ready=0
for _ in $(seq 1 60); do
  if docker exec cj-odoo-db pg_isready -U odoo >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Odoo database did not become ready" >&2; exit 1; fi
docker run --rm --network cj-odoo \
  -v /opt/cj-odoo/data:/var/lib/odoo \
  -v /opt/cj-odoo/config:/etc/odoo:ro \
  -e HOST=cj-odoo-db \
  -e USER=odoo \
  -e PASSWORD="$DB_PASS" \
  odoo:18.0 odoo -d odoo -i base --without-demo=all --stop-after-init
docker run -d --name cj-odoo --network cj-odoo --restart unless-stopped \
  -p 80:8069 \
  -v /opt/cj-odoo/data:/var/lib/odoo \
  -v /opt/cj-odoo/config:/etc/odoo:ro \
  -e HOST=cj-odoo-db \
  -e USER=odoo \
  -e PASSWORD="$DB_PASS" \
  odoo:18.0 odoo -d odoo
ready=0
for _ in $(seq 1 120); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/web/login || true)
  if [ "$code" != "000" ] && [ "$code" != "502" ] && [ "$code" != "503" ]; then
    ready=1
    break
  fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "the Odoo app did not start" >&2; exit 1; fi
ADMIN_SET=0
if docker exec -i cj-odoo odoo shell -d odoo \
  --db_host=cj-odoo-db --db_user=odoo --db_password="$DB_PASS" --no-http <<PY
env['res.users'].browse(2).write({'password': '$ADMIN_PASS'})
env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://$CJ_HOSTNAME')
env['ir.config_parameter'].sudo().set_param('web.base.url.freeze', 'True')
env.cr.commit()
PY
then
  ADMIN_SET=1
fi
if [ "$ADMIN_SET" -eq 1 ]; then
  cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin username: admin
Admin password: $ADMIN_PASS
Setup: open the URL and use the Apps menu to enable CRM, Sales, Invoicing, Accounting or Inventory.
Database password: $DB_PASS
EOF
else
  cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Admin username: admin
Admin password: admin (temporary default; change it immediately in Settings -> Users)
Setup: open the URL and use the Apps menu to enable CRM, Sales, Invoicing, Accounting or Inventory.
Database password: $DB_PASS
EOF
fi
