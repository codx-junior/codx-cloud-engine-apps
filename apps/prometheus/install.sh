apt-get update
apt-get install -y docker.io curl ca-certificates
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
mkdir -p /opt/cj-prometheus/config
cat > /opt/cj-prometheus/config/prometheus.yml <<'YAML'
global:
  scrape_interval: 15s
scrape_configs:
  - job_name: prometheus
    static_configs:
      - targets: ['localhost:9090']
YAML
docker rm -f cj-prometheus >/dev/null 2>&1 || true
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
cj_prepare_dir 'prom/prometheus:latest' '/prometheus' '/opt/cj-prometheus/data' 'cj-prometheus-data' '0'

docker run -d --name cj-prometheus --restart unless-stopped -p 80:9090 -v /opt/cj-prometheus/config/prometheus.yml:/etc/prometheus/prometheus.yml:ro -v /opt/cj-prometheus/data:/prometheus prom/prometheus:latest --config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/prometheus
for _ in $(seq 1 90); do
  if curl -fsS http://127.0.0.1/-/healthy >/dev/null 2>&1; then break; fi
  sleep 2
done
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
No login is enabled by default.
Configuration: /opt/cj-prometheus/config/prometheus.yml
EOF
