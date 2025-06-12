#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export APP_NAME=$1
export SERVER_POLICY="${APP_NAME}-post-server"
export POLICY_NAME="post-only-${APP_NAME}"
export APP_SELECTOR="${APP_NAME}-00001"

cat $DIR/post_only.yaml | envsubst > $DIR/gen_${APP_NAME}_post_only.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_post_only.yaml
