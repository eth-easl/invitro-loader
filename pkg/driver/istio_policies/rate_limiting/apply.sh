#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

# TODO: make sure Python is installed

cp $DIR/0_rate_limiter.yaml $DIR/gen_0_rate_limiter_adapted.yaml
python3 $DIR/adapt_config_map.py $@

kubectl apply -f $DIR/gen_0_rate_limiter_adapted.yaml
kubectl apply -f $DIR/1_tracker.yaml
kubectl apply -f $DIR/2_envoyfilter_external.yaml
kubectl apply -f $DIR/3_envoyfilter_internal.yaml

kubectl wait pod --all --for=condition=Ready --namespace=default