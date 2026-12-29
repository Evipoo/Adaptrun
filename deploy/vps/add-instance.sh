#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME_RAW="${1:-}"
TZ_VAL="${2:-UTC}"

if [[ -z "$NAME_RAW" ]]; then
  echo "Usage: $0 <slug> [IANA_TIMEZONE]" >&2
  echo "Example: $0 alex Europe/Athens" >&2
  exit 1
fi

SLUG="$(echo "$NAME_RAW" | tr '[:upper:]' '[:lower:]')"
if [[ ! "$SLUG" =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]]; then
  echo "Error: slug must be lowercase letters, digits, or hyphens (e.g. 'alex' or 'sarah-k')." >&2
  exit 1
fi

DOMAIN="run.yourdomain.com"
if [[ -f "$SCRIPT_DIR/.env" ]]; then
  ENV_DOMAIN="$(grep -E '^ADAPTRUN_DOMAIN=' "$SCRIPT_DIR/.env" | tail -n 1 | cut -d '=' -f2- | tr -d ' \r"'\''')"
  if [[ -n "$ENV_DOMAIN" ]]; then
    DOMAIN="$ENV_DOMAIN"
  fi
fi

INST_DIR="$SCRIPT_DIR/instances/$SLUG"
DATA_DIR="$INST_DIR/data"
ENV_FILE="$INST_DIR/.env"

if [[ -f "$ENV_FILE" ]]; then
  echo "Error: $ENV_FILE already exists. Refusing to overwrite an existing instance." >&2
  exit 1
fi

mkdir -p "$DATA_DIR"

if command -v python3 >/dev/null 2>&1; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
elif command -v openssl >/dev/null 2>&1; then
  TOKEN="$(openssl rand -base64 24 | tr '+/' '-_' | tr -d '=')"
else
  echo "Error: python3 or openssl is required to generate a random passphrase." >&2
  exit 1
fi

DISPLAY_NAME="$(echo "${SLUG:0:1}" | tr '[:lower:]' '[:upper:]')${SLUG:1}"
HOST="${SLUG}.${DOMAIN}"

cat > "$ENV_FILE" <<EOF
ADAPTRUN_INSTANCE_NAME=${DISPLAY_NAME}
ADAPTRUN_AUTH_TOKEN=${TOKEN}
ADAPTRUN_ALLOWED_HOSTS=${HOST}
ADAPTRUN_TRUST_PROXY_HEADERS=1
TZ=${TZ_VAL}
AUTO_SYNC_HOUR=5
EOF

chmod 600 "$ENV_FILE"

cat <<EOF
Created isolated AdaptRun instance: ${SLUG}
  Data dir : ${DATA_DIR}
  Env file : ${ENV_FILE} (chmod 600)
  URL      : https://${HOST}
  Passphrase (save in password manager): ${TOKEN}

1) Add this service to deploy/vps/docker-compose.yml:

  adaptrun-${SLUG}:
    <<: *adaptrun-instance
    container_name: adaptrun-${SLUG}
    env_file:
      - ./instances/${SLUG}/.env
    volumes:
      - ./instances/${SLUG}/data:/app/data

2) Add this site block to deploy/vps/Caddyfile:

${SLUG}.{\$ADAPTRUN_DOMAIN} {
	import adaptrun_headers
	reverse_proxy adaptrun-${SLUG}:8000
}

3) Apply changes:
  cd "${SCRIPT_DIR}" && docker compose up -d && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile
EOF
