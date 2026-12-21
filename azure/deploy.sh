#!/usr/bin/env bash
# Deploy ShutterAide to Azure Container Apps. The first run creates everything;
# later runs build a new image and release it.
#
#   az login
#   ./azure/deploy.sh
#
# Needs the Azure CLI and a running Docker. Keys are read from .env in the project
# root: GROQ_API_KEY is required, DATABASE_URL and LANGSMITH_* are optional.
# Without DATABASE_URL, transcripts are lost whenever the container restarts.
#
# Override any default below, e.g.  LOCATION=westeurope MIN_REPLICAS=1 ./azure/deploy.sh
# Remove everything:                az group delete -n shutteraide-rg
set -euo pipefail
cd "$(dirname "$0")/.."

APP=${APP:-shutteraide}
RESOURCE_GROUP=${RESOURCE_GROUP:-shutteraide-rg}
LOCATION=${LOCATION:-eastus}
ENVIRONMENT=${ENVIRONMENT:-shutteraide-env}
# 0 is cheapest but the first visit after a quiet spell is slow; 1 is always on.
MIN_REPLICAS=${MIN_REPLICAS:-0}

die() { echo "Error: $*" >&2; exit 1; }

# Read one value from .env without executing the file (URLs contain & and ?).
env_value() {
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" .env | tail -n 1 | tr -d '\r' \
    | sed -e 's/[[:space:]]*$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/"
}

command -v az >/dev/null || die "install the Azure CLI first: brew install azure-cli"
docker info >/dev/null 2>&1 || die "Docker is not running"
[ -f .env ] || die ".env not found; copy .env.example and fill it in"
SUBSCRIPTION=$(az account show --query id -o tsv 2>/dev/null) || die "run 'az login' first"

GROQ_API_KEY=$(env_value GROQ_API_KEY)
[ -n "$GROQ_API_KEY" ] || die "GROQ_API_KEY is empty in .env"

SECRETS=("groq-key=$GROQ_API_KEY")
ENV_VARS=("APP_ENV=deploy" "GROQ_API_KEY=secretref:groq-key")

DATABASE_URL=$(env_value DATABASE_URL)
if [ -n "$DATABASE_URL" ]; then
  SECRETS+=("database-url=$DATABASE_URL")
  ENV_VARS+=("DATABASE_URL=secretref:database-url")
else
  echo "Warning: no DATABASE_URL in .env, so transcripts will not survive a restart." >&2
fi

LANGSMITH_API_KEY=$(env_value LANGSMITH_API_KEY)
if [ -n "$LANGSMITH_API_KEY" ]; then
  SECRETS+=("langsmith-key=$LANGSMITH_API_KEY")
  ENV_VARS+=("LANGSMITH_API_KEY=secretref:langsmith-key")
  for name in LANGSMITH_PROJECT LANGSMITH_ENDPOINT; do
    value=$(env_value "$name")
    if [ -n "$value" ]; then ENV_VARS+=("$name=$value"); fi
  done
fi

# Registry names are global, so the default is made unique with the subscription id.
REGISTRY=${REGISTRY:-shutteraide$(echo "$SUBSCRIPTION" | tr -d '-' | cut -c1-8)}
IMAGE="$REGISTRY.azurecr.io/$APP:$(date +%Y%m%d-%H%M%S)"

echo "==> Building $IMAGE"
docker build --platform linux/amd64 -t "$IMAGE" .

echo "==> Preparing Azure resources"
az extension add --name containerapp --upgrade --only-show-errors
for provider in Microsoft.App Microsoft.OperationalInsights Microsoft.ContainerRegistry; do
  az provider register -n "$provider" --wait
done
az group create -n "$RESOURCE_GROUP" -l "$LOCATION" -o none
if ! az acr show -g "$RESOURCE_GROUP" -n "$REGISTRY" -o none 2>/dev/null; then
  az acr create -g "$RESOURCE_GROUP" -n "$REGISTRY" -l "$LOCATION" --sku Basic -o none
fi

echo "==> Pushing the image"
az acr login -n "$REGISTRY"
docker push "$IMAGE"

# One replica at most: chats live in memory and edited photos in a temp folder,
# so a second replica would not have them.
if az containerapp show -g "$RESOURCE_GROUP" -n "$APP" -o none 2>/dev/null; then
  echo "==> Releasing the new version"
  az containerapp secret set -g "$RESOURCE_GROUP" -n "$APP" --secrets "${SECRETS[@]}" -o none
  az containerapp update -g "$RESOURCE_GROUP" -n "$APP" --image "$IMAGE" \
    --min-replicas "$MIN_REPLICAS" --max-replicas 1 \
    --set-env-vars "${ENV_VARS[@]}" -o none
else
  echo "==> Creating the app"
  if ! az containerapp env show -g "$RESOURCE_GROUP" -n "$ENVIRONMENT" -o none 2>/dev/null; then
    az containerapp env create -g "$RESOURCE_GROUP" -n "$ENVIRONMENT" -l "$LOCATION" -o none
  fi
  az containerapp create -g "$RESOURCE_GROUP" -n "$APP" --environment "$ENVIRONMENT" \
    --image "$IMAGE" --registry-server "$REGISTRY.azurecr.io" --registry-identity system \
    --target-port 8501 --ingress external --cpu 1 --memory 2Gi \
    --min-replicas "$MIN_REPLICAS" --max-replicas 1 \
    --secrets "${SECRETS[@]}" --env-vars "${ENV_VARS[@]}" -o none
fi

echo "Live at https://$(az containerapp show -g "$RESOURCE_GROUP" -n "$APP" \
  --query properties.configuration.ingress.fqdn -o tsv)"
