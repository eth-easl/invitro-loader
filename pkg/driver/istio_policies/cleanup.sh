#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

for POLICY in $DIR/*/gen_*.yaml; do
    kubectl delete -f $POLICY
    rm $POLICY
done;

kubectl delete -f $DIR/mutual_tls/mtls.yaml
kubectl delete -f $DIR/rate_limiting/1_tracker.yaml
kubectl delete -f $DIR/rate_limiting/2_envoyfilter_external.yaml
kubectl delete -f $DIR/rate_limiting/3_envoyfilter_internal.yaml
kubectl delete -f $DIR/telemetry/0_istio_zipkin.yaml
kubectl delete -f $DIR/telemetry/1_access_logging.yaml