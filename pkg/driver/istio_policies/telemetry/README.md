# Telemetry (Zipkin tracing and Istio access logging)

Zipkin telemetry. Make sure Zipkin is installed in the cluster:

```bash
kubectl apply -f https://raw.githubusercontent.com/istio/istio/release-1.20/samples/addons/extras/zipkin.yaml
```