# Authorization policies

To do JWT + POST ONLY we need to write a combined rules. If deployed in two files, then a requests passes if it passes
one of the rules.

## JWT

- RequestAuthentication adds support for JWT, but still allows non-authorized users to access. It checks only for
  validity of JWT.
- AuthorizationPolicy disallow requests without a valid JWT, i.e., a valid JWT must be provided to each request

To execute a request do: `curl -H 'Authorization: Bearer $TOKEN`, where token is obtained with:
`TOKEN=$(curl https://raw.githubusercontent.com/istio/istio/release-1.26/security/tools/jwt/samples/demo.jwt -s) && echo "$TOKEN" | cut -d '.' -f2 - | base64 --decode`

Additional docs
on [https://istio.io/latest/docs/tasks/security/authorization/authz-jwt/](https://istio.io/latest/docs/tasks/security/authorization/authz-jwt/)

Non-used, but helpful resources:

- https://stackoverflow.com/questions/62416549/what-are-the-differences-between-authorization-policy-and-request-authentication
- https://www.infracloud.io/blogs/istio-authentication-authorization-policies/
- https://github.com/infracloudio/Python-Key-Generation/tree/main

## Allow HTTP POST method only

- https://istio.io/v1.7/docs/tasks/security/authorization/authz-deny/
