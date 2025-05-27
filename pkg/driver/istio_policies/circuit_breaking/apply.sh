#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export POLICY_NAME="circuit-breaker-$1"
export FUNCTION_URL=$2

cat $DIR/traffic_policy.yaml | envsubst > $DIR/gen_${APP_NAME}_traffic_policy.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_traffic_policy.yaml
