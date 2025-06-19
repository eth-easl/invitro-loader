#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export APP_NAME=$1
export LABEL="$1-00001"
export POLICY_NAME="sidecar-config-$1"

cat $DIR/sidecar_config.yaml | envsubst > $DIR/gen_${APP_NAME}_sidecar_config.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_sidecar_config.yaml
