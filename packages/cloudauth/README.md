# cloudauth

Tokens for a service running on Cloud Run, read from the metadata server with the service's own service account. There are no key files and no secrets to store.

- `IdTokenSource(audience)`: a Google-signed ID token for calling another Cloud Run service (its IAM `run.invoker` check). `IdTokenAuth` adds it to every httpx request as `Authorization: Bearer`.
- `AccessTokenSource()`: an OAuth access token for Google REST APIs (Model Armor, Secret Manager).
- `id_token_auth(audience)` returns `None` outside Cloud Run (`K_SERVICE` unset), so local runs send nothing extra.

Tokens are cached until a minute before they expire. A token is never logged. Any failure raises `TokenUnavailableError` with no detail from the response.
