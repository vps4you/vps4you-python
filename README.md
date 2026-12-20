# vps4you (Python SDK)

Official zero-dependency Python 3.10+ SDK for the [VPS4You REST API v2](https://vps4you.hu/openapi.yaml).

## Installation

```bash
pip install vps4you
```

## Quick Start

```python
import os
from vps4you import Vps4YouClient

client = Vps4YouClient(api_key=os.environ["VPS4YOU_TOKEN"])
vps_list = client.vps.list(per_page=25)
print(vps_list["data"])

resp = client.vps.power(vps_list["data"][0]["id"], "reboot", idempotency_key="reboot-py-20261220")
action = client.wait_for_action(resp["action"]["id"])
print(action["status"])
```

## Security Defaults

- HTTPS enforced by default (`http://` allowed only for localhost or explicit `allow_insecure_http=True`).
- Bearer tokens are redacted in `repr()`.
- Cross-origin redirects strip the `Authorization` header (up to 5 redirects).
- TLS verification uses `ssl.create_default_context()` and is never disabled.
- Response bodies are capped at 16 MiB by default.
- Retries (`429`, `502`, `503`, `504`) respect `Retry-After` (capped at 60s) and never retry non-idempotent `POST`/`PATCH` without `idempotency_key`.

## Testing

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
