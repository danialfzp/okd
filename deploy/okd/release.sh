#!/usr/bin/env bash
set -euo pipefail

: "${KUBECONFIG:?Set KUBECONFIG to the tunneled OKD configuration for the release identity.}"
namespace="${OKD_NAMESPACE:-morrow}"
repo=danialfzp/okd
directory="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cluster=(oc --namespace "$namespace")

commit="$(gh api "repos/$repo/branches/main" --jq 'if .protected then .commit.sha else "" end')"
if [[ ! "$commit" =~ ^[a-f0-9]{40}$ ]]; then
    echo "Could not determine the protected main commit." >&2
    exit 1
fi
conclusion="$(gh api --method GET "repos/$repo/actions/workflows/ci.yml/runs" \
    -f event=push -f branch=main -f head_sha="$commit" -f per_page=1 \
    --jq '.workflow_runs[0].conclusion // ""')"
if [[ "$conclusion" != success ]]; then
    echo "No successful CI run for $commit. Waiting for the next poll."
    exit 0
fi
deployment="$("${cluster[@]}" get deployment/morrow -o jsonpath='{.metadata.annotations.morrow\.release/commit}')"
if [[ "$deployment" == "$commit" ]]; then
    echo "$commit is already released."
    exit 0
fi

case "${OKD_BUILD_MODE:-prebuilt}" in
    native)
        build="$("${cluster[@]}" start-build bc/morrow --commit="$commit" -o name)"
        "${cluster[@]}" wait --for=jsonpath='{.status.phase}'=Complete --timeout=15m "$build"
        digest="$("${cluster[@]}" get "$build" -o jsonpath='{.status.output.to.imageDigest}')"
        ;;
    prebuilt)
        digest="$("${cluster[@]}" get "istag/morrow:ci-$commit" --ignore-not-found -o jsonpath='{.image.metadata.name}')"
        if [[ -z "$digest" ]]; then
            echo "Waiting for the prebuilt image for $commit."
            exit 0
        fi
        ;;
    *)
        echo "OKD_BUILD_MODE must be prebuilt or native." >&2
        exit 1
        ;;
esac
if [[ ! "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]; then
    echo "The candidate did not provide a usable image digest." >&2
    exit 1
fi
image="image-registry.openshift-image-registry.svc:5000/$namespace/morrow@$digest"

job="$("${cluster[@]}" set image --local -f "$directory/migration-job.yaml" "migrate=$image" -o yaml |
    "${cluster[@]}" create -f - -o name)"
if ! "${cluster[@]}" wait --for=condition=complete --timeout=330s "$job"; then
    "${cluster[@]}" logs "$job" || true
    exit 1
fi

# Only the release tag drives the Deployment's image trigger.
"${cluster[@]}" tag "morrow@$digest" morrow:release
# Wait for the image trigger to update the template before watching rollout.
"${cluster[@]}" wait --for="jsonpath={.spec.template.spec.containers[0].image}=$image" --timeout=2m deployment/morrow
"${cluster[@]}" rollout status deployment/morrow --timeout=10m
"${cluster[@]}" annotate deployment/morrow "morrow.release/commit=$commit" --overwrite
echo "Released $commit ($digest)."
