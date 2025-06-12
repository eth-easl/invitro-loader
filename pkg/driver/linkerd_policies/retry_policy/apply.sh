#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export APP_NAME=$1
export SERVER_POLICY="${APP_NAME}-retry-server"
export POLICY_NAME="retry-${APP_NAME}"
export APP_SELECTOR="${APP_NAME}-00001"

cat $DIR/retry_policy.yaml | envsubst > $DIR/gen_${APP_NAME}_retry_policy.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_retry_policy.yaml
