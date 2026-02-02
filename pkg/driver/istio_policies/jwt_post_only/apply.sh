#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export APP_NAME=$1
export LABEL="$1-00001"
export RA_POLICY_NAME="jwt-ra-$1"
export AP_POLICY_NAME="jwt-ap-$1"

cat $DIR/jwt_post_only.yaml | envsubst > $DIR/gen_${APP_NAME}_jwt_post_only.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_jwt_post_only.yaml
