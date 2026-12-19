#!/usr/bin/env bash
# Protected environment only. Terraform owns configuration, this job owns images.
set -euo pipefail
: "${PREFIX:?}" "${GITHUB_SHA:?}"
[[ "$PREFIX" =~ ^[a-z][a-z0-9]{5,12}$ && "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]] || exit 2
group="$PREFIX-rg"
registry="${PREFIX}acr"
tag="integrateiq:$GITHUB_SHA"
job="$PREFIX-migrate"
mode="${1:?publish, migrate or deploy}"

if [[ "$mode" == publish ]]; then
    az acr login --name "$registry" --only-show-errors
    docker push "$registry.azurecr.io/$tag"
    az acr repository update --name "$registry" --image "$tag" --write-enabled false --delete-enabled false --output none
elif [[ "$mode" != migrate && "$mode" != deploy ]]; then
    exit 2
fi

digest=$(az acr repository show --name "$registry" --image "$tag" --query digest -o tsv)
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 3
image="$registry.azurecr.io/integrateiq@$digest"
echo "Release image $image"
if [[ "$mode" == publish ]]; then exit 0; fi

az containerapp job update --name "$job" --resource-group "$group" --image "$image" --output none
run=$(az containerapp job start --name "$job" --resource-group "$group" --query name -o tsv)
[[ -n "$run" ]] || exit 4
status=""
for _ in {1..100}; do
    status=$(az containerapp job execution show --name "$job" --resource-group "$group" --job-execution-name "$run" --query properties.status -o tsv)
    case "$status" in
        Succeeded) break ;;
        Failed|Stopped|Degraded) echo "Migration $run failed" >&2; exit 5 ;;
    esac
    sleep 10
done
[[ "$status" == Succeeded ]] || { echo "Migration $run timed out" >&2; exit 6; }
if [[ "$mode" == migrate ]]; then exit 0; fi

apps=$(az containerapp list --resource-group "$group" --query '[].name' -o tsv)
for role in worker reconciliation diagnostics indexer api; do
    name="$PREFIX-$role"
    if ! grep -Fxq "$name" <<< "$apps"; then
        [[ "$role" == diagnostics || "$role" == indexer ]] && continue
        echo "Missing app $name" >&2
        exit 7
    fi
    az containerapp update --name "$name" --resource-group "$group" --image "$image" --output none
    ready=""
    running=""
    for _ in {1..60}; do
        ready=$(az containerapp show --name "$name" --resource-group "$group" \
            --query 'properties.latestReadyRevisionName' -o tsv)
        if [[ -n "$ready" ]]; then
            running=$(az containerapp revision show --name "$name" --resource-group "$group" --revision "$ready" \
                --query 'properties.template.containers[0].image' -o tsv)
            if [[ "$running" == "$image" ]]; then break; fi
        fi
        sleep 5
    done
    [[ -n "$ready" && "${running:-}" == "$image" ]] || exit 8
done
host=$(az containerapp show --name "$PREFIX-api" --resource-group "$group" --query properties.configuration.ingress.fqdn -o tsv)
curl --fail --silent --show-error --max-time 15 --retry 3 "https://$host/health/ready"
