#!/bin/bash

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" > /dev/null 2>&1 && pwd)"

for POLICY in $DIR/*/gen_*.yaml; do
    kubectl delete -f $POLICY
    rm $POLICY
done;