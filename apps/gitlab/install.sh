apt-get update
apt-get install -y docker.io curl ca-certificates
systemctl enable --now docker
for _ in $(seq 1 60); do
  if docker info >/dev/null 2>&1; then break; fi
  sleep 1
done
ROOT_PASS=$(openssl rand -hex 12)
docker rm -f cj-gitlab >/dev/null 2>&1 || true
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
cj_prepare_dir 'gitlab/gitlab-ce:latest' '/etc/gitlab' '/opt/cj-gitlab/config' 'cj-gitlab-config' '1'
cj_prepare_dir 'gitlab/gitlab-ce:latest' '/var/log/gitlab' '/opt/cj-gitlab/logs' 'cj-gitlab-logs' '1'
cj_prepare_dir 'gitlab/gitlab-ce:latest' '/var/opt/gitlab' '/opt/cj-gitlab/data' 'cj-gitlab-data' '1'

docker run -d --name cj-gitlab --restart unless-stopped -p 80:80 -e GITLAB_ROOT_PASSWORD="$ROOT_PASS" -e GITLAB_ROOT_EMAIL="admin@$CJ_HOSTNAME" -e GITLAB_OMNIBUS_CONFIG="external_url 'https://$CJ_HOSTNAME'; nginx['listen_port'] = 80; nginx['listen_https'] = false;" --shm-size 256m -v /opt/cj-gitlab/config:/etc/gitlab -v /opt/cj-gitlab/logs:/var/log/gitlab -v /opt/cj-gitlab/data:/var/opt/gitlab gitlab/gitlab-ce:latest
for _ in $(seq 1 240); do
  if curl -fsS http://127.0.0.1/users/sign_in >/dev/null 2>&1; then break; fi
  sleep 5
done
cat > "$USAGE_FILE" <<EOF
URL: https://$CJ_HOSTNAME/
Username: root
Password: $ROOT_PASS
Note: GitLab CE needs several minutes to finish its first start; usage is ready when the page answers.
EOF
