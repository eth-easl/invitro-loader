# Mutual TLS

Both `default` and `knative-serving` needs to have `istio-injection` label set to `enabled`.
Also, in `istio-sidecar-injector` config map `data.config.policy` needs to be set to `enabled`,
and then `activator` needs to be restarted. Mutual TLS policy can then be applied.

```bash
kubectl label namespace default istio-injection=enabled --overwrite
kubectl label namespace knative-serving istio-injection=enabled --overwrite

kubectl edit configmap -n istio-system  istio-sidecar-injector
kubectl rollout restart deployment activator -n knative-serving

kubectl apply -f mtls.yaml
```
