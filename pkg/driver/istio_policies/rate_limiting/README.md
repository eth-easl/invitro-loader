# Global rate limiting

There is a shared global request rate tracker with Redis database. Rate limiting is done based on `HOST` header (HTTP/1 'HOST' is mapped by Envoy to HTTP/2 uses `AUTHORITY` header)  -- see `3_envoyfilter_internal.yaml:26`.

To add a rate limiter for individual service, add an entry for it to `0_rate_limiter.yaml` in the following format.

```yaml
      - key: header_match
        value: "warm-function-6702809928267963293.default.10.200.3.4.sslip.io"
        rate_limit:
          unit: minute
          requests_per_unit: 1
```

There can be propagation delay, so after each configuration change it is advisable to delete and then reapply all 4 YAMLs.

Rate is configured in `adapt_config_map.py`

Documentation:
- https://istio.io/v1.20/docs/tasks/policy-enforcement/rate-limit/
- https://medium.com/@ishujeetpanjeta/mastering-istio-rate-limiting-for-efficient-traffic-management-ff5acbcde7b3
- https://www.envoyproxy.io/docs/envoy/v1.14.5/api-v2/api/v2/route/route_components.proto#route-headermatcher