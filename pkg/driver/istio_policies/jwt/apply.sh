#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

export APP_NAME=$1

cat $DIR/jwt.yaml | envsubst > $DIR/gen_${APP_NAME}_jwt.yaml
kubectl apply -f $DIR/gen_${APP_NAME}_jwt.yaml
