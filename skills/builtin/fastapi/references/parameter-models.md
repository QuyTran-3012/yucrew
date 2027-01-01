# Parameter Models

Use `Annotated[Model, Query()]`, `Header()`, `Cookie()`, or `Form()` to group related inputs. Multiple models can coexist with individual parameters and dependencies. Do not add dependency wrappers just to unpack fields into models.

Each model validates independently. Request fields stay flat, without keys named after the function parameters.

## Multiple and optional models

```python
from datetime import date
from typing import Annotated

from fastapi import FastAPI, Query
from pydantic import BaseModel, Field

app = FastAPI()


class Pagination(BaseModel, extra="forbid"):
    limit: int = Field(10, ge=1)
    offset: int = Field(0, ge=0)


class DateRange(BaseModel):
    start: date
    end: date


@app.get("/items/")
def read_items(
    pagination: Annotated[Pagination, Query()],
):
    return {"pagination": pagination}
```

* Use `Model | None` with `= None` to make a group optional. `| None` alone still makes it required.
* Apply the same pattern with `Header()`, `Cookie()`, and `Form()`.

## Extra fields and shared names

Each model's `extra` setting applies to all submitted fields in the same location, including sibling parameters and dependencies. For forms, this includes files.

* `extra="forbid"` rejects sibling fields outside that model.

Shared names or aliases are validated independently by every model that declares them. Keep their types and constraints compatible. Use distinct names or aliases for independent inputs.

## Forms and unions

Forms require `python-multipart`, which is included in `fastapi[standard]`. Combine form models with other form models, individual `Form` parameters, and `File` parameters. Use `multipart/form-data` when uploading files.

Forms also support optional unions such as `contact: Annotated[Person | Company | None, Form(discriminator="kind")] = None`. Give each model a distinct `Literal` value for `kind`. Unions can coexist with other unions, models, form fields, and files.

An empty submitted form value counts as supplying a field and triggers validation. Omitted boolean fields use defaults or produce missing-field errors. Use `False` defaults for HTML checkboxes.

See the [query model documentation](https://fastapi.tiangolo.com/tutorial/query-param-models/) and [form model documentation](https://fastapi.tiangolo.com/tutorial/request-form-models/) for more examples.
