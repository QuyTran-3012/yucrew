# Upgrade existing FastAPI code

## Move parameter and dependency declarations into `Annotated`

In path operations and dependencies, move FastAPI markers such as `Path`, `Query`, `Body`, `File`, `Depends`, and `Security` from the default into `typing.Annotated`. Keep actual defaults on the parameter. Preserve aliases, constraints, and security scopes.

| Existing declaration | Updated declaration |
| --- | --- |
| `q: str = Query(..., min_length=1)` | `q: Annotated[str, Query(min_length=1)]` |
| `limit: int = Query(20, ge=1)` | `limit: Annotated[int, Query(ge=1)] = 20` |
| `token: str \| None = Header(None, alias="X-Token")` | `token: Annotated[str \| None, Header(alias="X-Token")] = None` |
| `user: User = Depends(get_user)` | Define `UserDep = Annotated[User, Depends(get_user)]` and use `user: UserDep`. |

If a required parameter now follows a defaulted one, check positional Python callers before reordering or making parameters keyword-only. Where the same dependency runs only for its side effects, reuse the alias in `dependencies=[UserDep]` if the callable, scopes, and options match. See [dependencies in decorators](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-in-path-operation-decorators/).

Replace `regex=` with `pattern=` in FastAPI parameters and Pydantic fields. FastAPI parameter helpers reject unknown keywords. Move documentation metadata such as `Query(custom="value")` to `Query(json_schema_extra={"custom": "value"})`. Keep validation constraints such as `min_length` on the parameter.

## Required fields and omitted input

* Replace `name: str = ...` with `name: str` and `price: float = Field(..., gt=0)` with `price: float = Field(gt=0)`. Preserve real defaults and default factories. A nullable field such as `description: str | None` still requires the key in Pydantic v2. Use `= None` when clients can omit it, including v1 fields that relied on an implicit default. See [required and nullable fields](https://pydantic.dev/docs/validation/latest/get-started/migration/#required-optional-and-nullable-fields).
* Browsers omit unchecked HTML checkboxes. Use `subscribed: Annotated[bool, Form()] = False` when unchecked means false. An omitted required boolean produces a validation error. See [boolean form fields](https://fastapi.tiangolo.com/tutorial/request-forms/#boolean-form-fields).
* If a client sends JSON `null` to request a default, have it omit the key. For `count: Annotated[int, Body(embed=True)] = 10`, `{}` uses 10 and `{"count": null}` fails validation. With `int | None`, explicit null gives `None`.
* If a validator must normalize an omitted default, opt in with `Field(validate_default=True)` or `Query(validate_default=True)`. An omitted parameter-model field still stays out of `model_dump(exclude_unset=True)`.

## Pydantic v1 models and settings

* Migrate `pydantic.v1` models to v2. For partial updates, change `item.dict(exclude_unset=True)` to `item.model_dump(exclude_unset=True)` so omitted fields stay out of the update. See [FastAPI's Pydantic migration guide](https://fastapi.tiangolo.com/how-to/migrate-from-pydantic-v1-to-pydantic-v2/).
* For `from pydantic import BaseSettings`, add `pydantic-settings` and import `BaseSettings` and `SettingsConfigDict` from `pydantic_settings`. Move the nested `Config` to `model_config = SettingsConfigDict(...)`, retaining values such as `env_file` and `env_prefix`. See [settings](https://fastapi.tiangolo.com/advanced/settings/).
* Replace `orm_mode = True` with `model_config = ConfigDict(from_attributes=True)` using `pydantic.ConfigDict`. Carry over other model configuration and replace `Item.from_orm(row)` with `Item.model_validate(row)`. See [Pydantic's migration guide](https://pydantic.dev/docs/validation/latest/get-started/migration/).

## Group repeated parameters in a Pydantic model

When routes repeat filters or use a dependency solely to collect parameters, give them a shared input type. For routes with `limit: int = Query(20, ge=1, le=100)` and `offset: int = Query(0, ge=0)`, use `page: Page` in each signature. Copy each route's existing defaults and constraints.

```python
from typing import Annotated

from fastapi import Query
from pydantic import BaseModel, Field


class Pagination(BaseModel):
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0)


Page = Annotated[Pagination, Query()]
```

Clients still send `?limit=20&offset=0`. A bare `page: Pagination` would create a request body. Match the original source (`Query`, `Header`, `Cookie`, or `Form`), names, aliases, defaults, and constraints. Adding `extra="forbid"` can reject previously accepted sibling fields. Keep dependencies that perform authorization, I/O, or other work. See [parameter models](parameter-models.md).


## Inject resources shared across requests

Look for `@app.on_event("startup")` and `"shutdown"` handlers or a `FastAPI(lifespan=...)` handler that stores a client or pool on `app.state` or in a global. Move resource ownership to a lifespan dependency and inject its value into consumers. Trace middleware and mounted-app access before removing shared state. Keep library-owned lifespan handlers when the library manages its own resources.

```python
from typing import Annotated

from fastapi import Depends
from httpx import AsyncClient


async def get_client():
    async with AsyncClient(base_url="https://example.org") as client:
        yield client


ClientDep = Annotated[AsyncClient, Depends(get_client, scope="lifespan")]
```

Replace `request.app.state.client` in a route with a `client: ClientDep` parameter. Preserve the client's configuration. FastAPI opens it once per worker at startup and closes it at shutdown. Any inputs to a lifespan dependency must themselves be lifespan dependencies. Register startup work with no consumer in `FastAPI(dependencies=[Depends(initialize, scope="lifespan")])`. See [lifespan dependencies](https://fastapi.tiangolo.com/advanced/lifespan/).

Set `app.dependency_overrides[get_client]` before entering `with TestClient(app) as client` so startup uses the override. Make two requests in that context and verify setup and cleanup each run once. See [testing lifespan dependencies](https://fastapi.tiangolo.com/advanced/testing-lifespan/).

### Request-scoped resources and cleanup

* If a background task receives a request's session or ORM object, pass the committed record's ID and open a session inside the task. For a stream that reads rows while yielding, keep the default request scope. If only a pre-stream authorization check needs the session, `Depends(get_session, scope="function")` releases it before sending the response. See [dependency scopes](https://fastapi.tiangolo.com/advanced/advanced-dependencies/#dependencies-with-yield-and-scope).
* If a `yield` dependency catches an exception only to log it or roll back, add a bare `raise` so the app's exception handler receives it. Preserve intentional exception translations. Exercise the failing path. See [dependencies with yield and except](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/#dependencies-with-yield-and-except).

## Update authentication code copied from older tutorials

* For signed JWTs, replace `from jose import jwt` with PyJWT's `import jwt` and catch `jwt.InvalidTokenError` in place of `jose.JWTError`. Keep the signing key, allowed algorithms, and claim checks, including issuer and audience where used. Test a valid token issued by the old code and an expired token. Remove `python-jose` once its other uses are gone.
* For `passlib.context.CryptContext`, use `pwdlib[argon2]` and `pwdlib.PasswordHash.recommended()` for new hashes. Keep a compatible verifier for every stored format, including Passlib where needed. A successful login provides the password to rehash with Argon2. Test an existing hash and a new one. See [the authentication tutorial](https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/).

## Serve a frontend build with `app.frontend()`

Replace a frontend-serving `StaticFiles` mount or a catch-all route returning `dist/index.html` with `app.frontend("/", directory="dist")`, preserving the public prefix and build directory. Remove the old catch-all because regular routes take priority. Keep asset-only mounts such as a template's `/static` directory.

For browser navigation, the default fallback serves a built `404.html` with status 404 when present and otherwise can serve `index.html`. Use `fallback="index.html"` if the old handler always served the single-page app for HTML navigation or `fallback=None` for ordinary 404s. Check an API route, a built asset, a missing asset, and a frontend deep link with `Accept: text/html`. See [frontends](https://fastapi.tiangolo.com/tutorial/frontend/).

## Other patterns to check when present

* **Context manager wrappers.** If a dependency only enters a context manager factory and yields its value, pass the decorated factory to `Depends`. Verify FastAPI can supply its inputs, keep the scope, and move dependency overrides from the wrapper to the factory. See [dependencies with yield](https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/).
* **Manual concurrency limits.** A per-worker semaphore around a dependency can become `Depends(get_resource, max_concurrency=n)` when both cover the same interval. Reuse one `Annotated` alias across routes sharing the limit. A `yield` dependency holds its slot through cleanup. See [dependency concurrency limits](dependencies.md#limit-dependency-concurrency).
* **Manual JSON serialization.** For `JSONResponse(content=jsonable_encoder(item))` or deprecated `ORJSONResponse` and `UJSONResponse` used for speed, return the value directly. Declare its return type or use `response_model=PublicItem` to filter internal fields. Preserve custom status codes, headers, cookies, and encoding. See [responses](responses.md).
* **Hand-framed streams.** For JSON with a newline per item, yield typed items. For hand-built SSE `data:` lines, use `fastapi.sse.EventSourceResponse`. Use `ServerSentEvent(raw_data=...)` for existing plain text. Preserve event names, IDs, retries, and the media type clients consume. See [streaming](streaming.md).
* **Custom upload limits.** For a total request byte limit, check whether `max_body_size` covers the same routes. It counts bytes as read, including chunked uploads, and returns 413 if exceeded before the response starts. For multipart parsing, use `form_limits` for file counts, field counts, and text field sizes. Keep per-file byte limits separate. See [request body limits](https://fastapi.tiangolo.com/advanced/request-body-limits/).
* **Route introspection.** Treat the structure of `app.routes` and `router.routes` as an implementation detail. Use `app.openapi()["paths"]` for documented operations or `request.url_for(...)` to build a URL. When tooling needs actual routes and effective paths, use `fastapi.routing.iter_route_contexts(app.routes)` and read `context.path` and `context.route`. Routers can be nested or included under several prefixes.

## Verify the migration

Run affected tests and compare the changed routes in `app.openapi()` before and after. Exercise omitted and invalid inputs as well as successful requests.
