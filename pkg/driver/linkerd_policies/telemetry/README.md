# Distributed tracing

Istio uses Zipkin. Linkerd uses Jaeger.

https://linkerd.io/2-edge/tasks/distributed-tracing/

# Access logging

```bash
kubectl annotate ns default config.linkerd.io/access-log=apache --overwrite
```