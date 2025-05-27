#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

kubectl apply -f $DIR/0_istio_zipkin.yaml
kubectl apply -f $DIR/1_access_logging.yaml