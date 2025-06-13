#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export APP_NAME=$1
export APP_SELECTOR="${APP_NAME}-00001"
export POLICY_NAME="rate-limiting-${APP_NAME}-server"
export RATE_LIMITING_POLICY_NAME="rate-limiting-policy-${APP_NAME}-server"

cat $DIR/rate_limiting.yaml | envsubst > $DIR/gen_${APP_NAME}_rate_limiting.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_rate_limiting.yaml
