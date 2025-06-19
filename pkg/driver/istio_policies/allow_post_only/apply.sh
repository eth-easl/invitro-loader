#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export POLICY_NAME="post-only-$1"
export APP_NAME=$1
export LABEL="$1-00001"

cat $DIR/post_only.yaml | envsubst > $DIR/gen_${APP_NAME}_post_only.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_post_only.yaml
