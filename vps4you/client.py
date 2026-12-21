"""High-level resource namespaces and client for VPS4You REST API v2."""

from __future__ import annotations

import math
import ssl
import time
from typing import Any, Callable, Mapping

from .errors import Vps4YouError
from .http import (
    DEFAULT_BASE_URL,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_MAX_RETRIES,
    DEFAULT_MAX_RETRY_AFTER,
    DEFAULT_TIMEOUT,
    HttpClient,
    TransportFunc,
    encode_segment,
)

_TERMINAL_ACTION_STATUSES = frozenset({"completed", "failed", "cancelled"})


class _Resource:
    def __init__(self, http: HttpClient) -> None:
        self._http = http


class AccountResource(_Resource):
    def get(self) -> dict[str, Any]:
        return self._http.request("GET", "/account")


class CatalogResource(_Resource):
    def health(self) -> dict[str, Any]:
        return self._http.request("GET", "/health", auth=False)

    def openapi(self) -> str:
        return self._http.request("GET", "/openapi.yaml", auth=False)

    def packages(self, *, type: str | None = None, subtype: str | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/packages", query={"type": type, "subtype": subtype, "page": page, "per_page": per_page})

    def templates(self, *, package_id: int | None = None, service_id: int | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/templates", query={"package_id": package_id, "service_id": service_id, "page": page, "per_page": per_page})


class BillingResource(_Resource):
    def balance(self, *, currency: str | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/billing/balance", query={"currency": currency})

    def invoices(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/billing/invoices", query={"page": page, "per_page": per_page})

    def transactions(self, *, currency: str | None = None, service_id: int | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/billing/transactions", query={"currency": currency, "service_id": service_id, "page": page, "per_page": per_page})

    def get_protection(self) -> dict[str, Any]:
        return self._http.request("GET", "/billing/protection")

    def update_protection(self, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", "/billing/protection", body=dict(body), idempotency_key=idempotency_key)

    def list_auto_renewal(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/billing/auto-renewal", query={"page": page, "per_page": per_page})

    def set_auto_renewal(self, service_id: int | str, body: Mapping[str, Any] | None = None, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PUT", f"/billing/auto-renewal/{encode_segment(service_id, 'service_id')}", body=dict(body or {}), idempotency_key=idempotency_key)

    def delete_auto_renewal(self, service_id: int | str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("DELETE", f"/billing/auto-renewal/{encode_segment(service_id, 'service_id')}", idempotency_key=idempotency_key)

    def list_alerts(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/billing/alerts", query={"page": page, "per_page": per_page})


class ActionsResource(_Resource):
    def list(self, *, status: str | None = None, resource_type: str | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/actions", query={"status": status, "resource_type": resource_type, "page": page, "per_page": per_page})

    def get(self, action_id: str) -> dict[str, Any]:
        return self._http.request("GET", f"/actions/{encode_segment(action_id, 'action_id')}")

    def wait_until_done(
        self,
        action_id: str,
        *,
        poll_interval: float = 2.0,
        max_poll_interval: float = 10.0,
        timeout: float = 300.0,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> dict[str, Any]:
        if not math.isfinite(timeout) or timeout <= 0:
            raise Vps4YouError("timeout must be a positive finite number.", code="invalid_config")
        deadline = time.monotonic() + timeout
        delay = max(0.05, poll_interval if math.isfinite(poll_interval) else 2.0)
        max_delay = max(delay, max_poll_interval if math.isfinite(max_poll_interval) else 10.0)
        while True:
            resp = self.get(action_id)
            if not isinstance(resp, dict) or not isinstance(resp.get("data"), dict):
                raise Vps4YouError("Invalid action response payload.", code="decode_error")
            action = resp["data"]
            if on_progress:
                on_progress(action)
            status = action.get("status")
            if status in _TERMINAL_ACTION_STATUSES:
                if status in ("failed", "cancelled"):
                    err = action.get("error") or {}
                    raise Vps4YouError(
                        err.get("message") or f"Action {action_id} ended with status {status}.",
                        code=err.get("code") or f"action_{status}",
                        details=action,
                    )
                return action
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Vps4YouError(f"Timed out waiting for action {action_id}.", code="wait_timeout", details=action)
            sleep_fn(min(delay, remaining))
            delay = min(delay * 1.5, max_delay)


class VpsResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/vps", query={"page": page, "per_page": per_page})

    def get(self, vps_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}")

    def quote(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._http.request("POST", "/vps/quote", body=dict(body))

    def create(self, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", "/vps", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def update(self, vps_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("PATCH", f"/vps/{encode_segment(vps_id, 'vps_id')}", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def delete(self, vps_id: int | str, *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("DELETE", f"/vps/{encode_segment(vps_id, 'vps_id')}", idempotency_key=idempotency_key, dry_run=dry_run)

    def power(self, vps_id: int | str, command: str, *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {"command": command}
        if dry_run:
            payload["dry_run"] = True
        return self._http.request("POST", f"/vps/{encode_segment(vps_id, 'vps_id')}/power", body=payload, idempotency_key=idempotency_key)

    def reinstall(self, vps_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/vps/{encode_segment(vps_id, 'vps_id')}/reinstall", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def metrics(self, vps_id: int | str, *, timeframe: str | None = None, cf: str | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/metrics", query={"timeframe": timeframe, "cf": cf})

    def ips(self, vps_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/ips")

    def get_firewall(self, vps_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/firewall")

    def set_firewall(self, vps_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("PUT", f"/vps/{encode_segment(vps_id, 'vps_id')}/firewall", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def delete_firewall(self, vps_id: int | str, *, idempotency_key: str | None = None, dry_run: bool = False) -> Any:
        return self._http.request("DELETE", f"/vps/{encode_segment(vps_id, 'vps_id')}/firewall", idempotency_key=idempotency_key, dry_run=dry_run)

    def ddos_logs(self, vps_id: int | str, *, days: int | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/ddos-logs", query={"days": days, "page": page, "per_page": per_page})

    def list_iso(self, vps_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/iso")

    def mount_iso(self, vps_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/vps/{encode_segment(vps_id, 'vps_id')}/iso", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def unmount_iso(self, vps_id: int | str, *, upload_id: int | None = None, idempotency_key: str | None = None, dry_run: bool = False) -> Any:
        return self._http.request("DELETE", f"/vps/{encode_segment(vps_id, 'vps_id')}/iso", query={"upload_id": upload_id}, idempotency_key=idempotency_key, dry_run=dry_run)

    def wait_until_ready(
        self,
        vps_id: int | str,
        *,
        poll_interval: float = 2.0,
        max_poll_interval: float = 10.0,
        timeout: float = 300.0,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> dict[str, Any]:
        if not math.isfinite(timeout) or timeout <= 0:
            raise Vps4YouError("timeout must be a positive finite number.", code="invalid_config")
        deadline = time.monotonic() + timeout
        delay = max(0.05, poll_interval if math.isfinite(poll_interval) else 2.0)
        max_delay = max(delay, max_poll_interval if math.isfinite(max_poll_interval) else 10.0)
        while True:
            resp = self.get(vps_id)
            if not isinstance(resp, dict) or not isinstance(resp.get("data"), dict):
                raise Vps4YouError("Invalid VPS response payload.", code="decode_error")
            vps = resp["data"]
            if on_progress:
                on_progress(vps)
            status = vps.get("status")
            power_status = vps.get("power_status")
            if status == "active" and (not power_status or power_status == "running"):
                return vps
            if status in ("deleted", "suspended"):
                raise Vps4YouError(f"VPS {vps_id} entered terminal status {status}.", code=f"vps_{status}", details=vps)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Vps4YouError(f"Timed out waiting for VPS {vps_id} to become ready.", code="wait_timeout", details=vps)
            sleep_fn(min(delay, remaining))
            delay = min(delay * 1.5, max_delay)


class DomainsResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/domains", query={"page": page, "per_page": per_page})

    def check(self, domain: str) -> dict[str, Any]:
        return self._http.request("POST", "/domains/check", body={"domain": domain})

    def get(self, domain_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/domains/{encode_segment(domain_id, 'domain_id')}")

    def get_nameservers(self, domain_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/domains/{encode_segment(domain_id, 'domain_id')}/nameservers")

    def update_nameservers(self, domain_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PUT", f"/domains/{encode_segment(domain_id, 'domain_id')}/nameservers", body=dict(body), idempotency_key=idempotency_key)

    def get_dnssec(self, domain_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/domains/{encode_segment(domain_id, 'domain_id')}/dnssec")

    def get_authcode(self, domain_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/domains/{encode_segment(domain_id, 'domain_id')}/authcode")


class DnsResource(_Resource):
    def list(self, domain_id: int | str, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/domains/{encode_segment(domain_id, 'domain_id')}/dns", query={"page": page, "per_page": per_page})

    def create(self, domain_id: int | str, record: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", f"/domains/{encode_segment(domain_id, 'domain_id')}/dns", body=dict(record), idempotency_key=idempotency_key)

    def update(self, domain_id: int | str, record_id: int | str, record: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request(
            "PATCH",
            f"/domains/{encode_segment(domain_id, 'domain_id')}/dns/{encode_segment(record_id, 'record_id')}",
            body=dict(record),
            idempotency_key=idempotency_key,
        )

    def delete(self, domain_id: int | str, record_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request(
            "DELETE",
            f"/domains/{encode_segment(domain_id, 'domain_id')}/dns/{encode_segment(record_id, 'record_id')}",
            idempotency_key=idempotency_key,
        )


class WebResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/web", query={"page": page, "per_page": per_page})

    def get(self, web_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/web/{encode_segment(web_id, 'web_id')}")

    def apps_catalog(self) -> dict[str, Any]:
        return self._http.request("GET", "/web/apps/catalog")


class S3Resource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/s3", query={"page": page, "per_page": per_page})

    def list_buckets(self, s3_id: int | str, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/s3/{encode_segment(s3_id, 's3_id')}/buckets", query={"page": page, "per_page": per_page})

    def create_bucket(self, s3_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", f"/s3/{encode_segment(s3_id, 's3_id')}/buckets", body=dict(body), idempotency_key=idempotency_key)

    def delete_bucket(self, s3_id: int | str, bucket: str, *, idempotency_key: str | None = None) -> None:
        return self._http.request(
            "DELETE",
            f"/s3/{encode_segment(s3_id, 's3_id')}/buckets/{encode_segment(bucket, 'bucket')}",
            idempotency_key=idempotency_key,
        )


class VpnResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/vpn", query={"page": page, "per_page": per_page})

    def get(self, vpn_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/vpn/{encode_segment(vpn_id, 'vpn_id')}")


class SshKeysResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/ssh-keys", query={"page": page, "per_page": per_page})

    def create(self, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", "/ssh-keys", body=dict(body), idempotency_key=idempotency_key)

    def delete(self, key_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/ssh-keys/{encode_segment(key_id, 'key_id')}", idempotency_key=idempotency_key)

    def set_default(self, key_id: int | str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", f"/ssh-keys/{encode_segment(key_id, 'key_id')}/default", idempotency_key=idempotency_key)


class CloudInitResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/cloud-init-profiles", query={"page": page, "per_page": per_page})

    def create(self, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", "/cloud-init-profiles", body=dict(body), idempotency_key=idempotency_key)

    def update(self, profile_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", f"/cloud-init-profiles/{encode_segment(profile_id, 'profile_id')}", body=dict(body), idempotency_key=idempotency_key)

    def delete(self, profile_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/cloud-init-profiles/{encode_segment(profile_id, 'profile_id')}", idempotency_key=idempotency_key)


class WebhooksResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/webhooks", query={"page": page, "per_page": per_page})

    def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._http.request("POST", "/webhooks", body=dict(body))

    def update(self, webhook_id: int | str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._http.request("PATCH", f"/webhooks/{encode_segment(webhook_id, 'webhook_id')}", body=dict(body))

    def delete(self, webhook_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/webhooks/{encode_segment(webhook_id, 'webhook_id')}", idempotency_key=idempotency_key)

    def test(self, webhook_id: int | str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", f"/webhooks/{encode_segment(webhook_id, 'webhook_id')}/test", idempotency_key=idempotency_key)

    def deliveries(self, webhook_id: int | str, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/webhooks/{encode_segment(webhook_id, 'webhook_id')}/deliveries", query={"page": page, "per_page": per_page})


class TokensResource(_Resource):
    def list(self, *, include_revoked: bool | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/tokens", query={"include_revoked": include_revoked, "page": page, "per_page": per_page})

    def create(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._http.request("POST", "/tokens", body=dict(body))

    def revoke(self, token_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/tokens/{encode_segment(token_id, 'token_id')}", idempotency_key=idempotency_key)


class AuditResource(_Resource):
    def list(self, **params: Any) -> dict[str, Any]:
        return self._http.request("GET", "/audit-log", query=params)


class OrganizationsResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/organizations", query={"page": page, "per_page": per_page})

    def get(self, org_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/organizations/{encode_segment(org_id, 'org_id')}")

    def create(self, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", "/organizations", body=dict(body), idempotency_key=idempotency_key)

    def update(self, org_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", f"/organizations/{encode_segment(org_id, 'org_id')}", body=dict(body), idempotency_key=idempotency_key)

    def delete(self, org_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/organizations/{encode_segment(org_id, 'org_id')}", idempotency_key=idempotency_key)

    def list_members(self, org_id: int | str, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/organizations/{encode_segment(org_id, 'org_id')}/members", query={"page": page, "per_page": per_page})

    def update_member(self, org_id: int | str, member_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", f"/organizations/{encode_segment(org_id, 'org_id')}/members/{encode_segment(member_id, 'member_id')}", body=dict(body), idempotency_key=idempotency_key)

    def remove_member(self, org_id: int | str, member_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/organizations/{encode_segment(org_id, 'org_id')}/members/{encode_segment(member_id, 'member_id')}", idempotency_key=idempotency_key)

    def list_invitations(self, org_id: int | str, *, pending_only: bool | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/organizations/{encode_segment(org_id, 'org_id')}/invitations", query={"pending_only": pending_only, "page": page, "per_page": per_page})

    def create_invitation(self, org_id: int | str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._http.request("POST", f"/organizations/{encode_segment(org_id, 'org_id')}/invitations", body=dict(body))

    def delete_invitation(self, org_id: int | str, invite_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/organizations/{encode_segment(org_id, 'org_id')}/invitations/{encode_segment(invite_id, 'invite_id')}", idempotency_key=idempotency_key)


class ProjectsResource(_Resource):
    def list(self, *, org_id: int | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/projects", query={"org_id": org_id, "page": page, "per_page": per_page})

    def get(self, project_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/projects/{encode_segment(project_id, 'project_id')}")

    def create(self, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", "/projects", body=dict(body), idempotency_key=idempotency_key)

    def update(self, project_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", f"/projects/{encode_segment(project_id, 'project_id')}", body=dict(body), idempotency_key=idempotency_key)

    def delete(self, project_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/projects/{encode_segment(project_id, 'project_id')}", idempotency_key=idempotency_key)

    def list_resources(self, project_id: int | str, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/projects/{encode_segment(project_id, 'project_id')}/resources", query={"page": page, "per_page": per_page})

    def assign_resource(self, project_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", f"/projects/{encode_segment(project_id, 'project_id')}/resources", body=dict(body), idempotency_key=idempotency_key)

    def remove_resource(self, project_id: int | str, service_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/projects/{encode_segment(project_id, 'project_id')}/resources/{encode_segment(service_id, 'service_id')}", idempotency_key=idempotency_key)


class SnapshotsResource(_Resource):
    def list(self, *, vps_id: int | None = None, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/snapshots", query={"vps_id": vps_id, "page": page, "per_page": per_page})

    def list_for_vps(self, vps_id: int | str, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/snapshots", query={"page": page, "per_page": per_page})

    def get(self, vps_id: int | str, snapshot_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/vps/{encode_segment(vps_id, 'vps_id')}/snapshots/{encode_segment(snapshot_id, 'snapshot_id')}")

    def create(self, vps_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/vps/{encode_segment(vps_id, 'vps_id')}/snapshots", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def restore(self, vps_id: int | str, snapshot_id: int | str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("POST", f"/vps/{encode_segment(vps_id, 'vps_id')}/snapshots/{encode_segment(snapshot_id, 'snapshot_id')}/restore", idempotency_key=idempotency_key)

    def delete(self, vps_id: int | str, snapshot_id: int | str, *, idempotency_key: str | None = None) -> Any:
        return self._http.request("DELETE", f"/vps/{encode_segment(vps_id, 'vps_id')}/snapshots/{encode_segment(snapshot_id, 'snapshot_id')}", idempotency_key=idempotency_key)


class GoldenImagesResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/golden-images", query={"page": page, "per_page": per_page})

    def get(self, image_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/golden-images/{encode_segment(image_id, 'image_id')}")

    def create(self, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", "/golden-images", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def update(self, image_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", f"/golden-images/{encode_segment(image_id, 'image_id')}", body=dict(body), idempotency_key=idempotency_key)

    def delete(self, image_id: int | str, *, idempotency_key: str | None = None) -> None:
        return self._http.request("DELETE", f"/golden-images/{encode_segment(image_id, 'image_id')}", idempotency_key=idempotency_key)

    def deploy(self, image_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/golden-images/{encode_segment(image_id, 'image_id')}/deploy", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)


class FloatingIpsResource(_Resource):
    def list(self, *, page: int | None = None, per_page: int | None = None) -> dict[str, Any]:
        return self._http.request("GET", "/floating-ips", query={"page": page, "per_page": per_page})

    def create(self, body: Mapping[str, Any] | None = None, *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", "/floating-ips", body=dict(body or {}), idempotency_key=idempotency_key, dry_run=dry_run)

    def get(self, floating_ip_id: int | str) -> dict[str, Any]:
        return self._http.request("GET", f"/floating-ips/{encode_segment(floating_ip_id, 'floating_ip_id')}")

    def update(self, floating_ip_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self._http.request("PATCH", f"/floating-ips/{encode_segment(floating_ip_id, 'floating_ip_id')}", body=dict(body), idempotency_key=idempotency_key)

    def delete(self, floating_ip_id: int | str, *, idempotency_key: str | None = None) -> dict[str, Any] | None:
        return self._http.request("DELETE", f"/floating-ips/{encode_segment(floating_ip_id, 'floating_ip_id')}", idempotency_key=idempotency_key)

    def assign(self, floating_ip_id: int | str, body: Mapping[str, Any], *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/floating-ips/{encode_segment(floating_ip_id, 'floating_ip_id')}/assign", body=dict(body), idempotency_key=idempotency_key, dry_run=dry_run)

    def unassign(self, floating_ip_id: int | str, body: Mapping[str, Any] | None = None, *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/floating-ips/{encode_segment(floating_ip_id, 'floating_ip_id')}/unassign", body=dict(body or {}), idempotency_key=idempotency_key, dry_run=dry_run)

    def renew(self, floating_ip_id: int | str, body: Mapping[str, Any] | None = None, *, idempotency_key: str | None = None, dry_run: bool = False) -> dict[str, Any]:
        return self._http.request("POST", f"/floating-ips/{encode_segment(floating_ip_id, 'floating_ip_id')}/renew", body=dict(body or {}), idempotency_key=idempotency_key, dry_run=dry_run)


class Vps4YouClient:
    """Official zero-dependency client for VPS4You REST API v2."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
        max_retry_after: float = DEFAULT_MAX_RETRY_AFTER,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        user_agent: str | None = None,
        allow_insecure_http: bool = False,
        ssl_context: ssl.SSLContext | None = None,
        transport: TransportFunc | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http = HttpClient(
            api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            max_retry_after=max_retry_after,
            max_response_bytes=max_response_bytes,
            user_agent=user_agent,
            allow_insecure_http=allow_insecure_http,
            ssl_context=ssl_context,
            transport=transport,
            sleep_fn=sleep_fn,
        )
        self.account = AccountResource(self.http)
        self.vps = VpsResource(self.http)
        self.domains = DomainsResource(self.http)
        self.dns = DnsResource(self.http)
        self.web = WebResource(self.http)
        self.s3 = S3Resource(self.http)
        self.vpn = VpnResource(self.http)
        self.ssh_keys = SshKeysResource(self.http)
        self.cloud_init = CloudInitResource(self.http)
        self.webhooks = WebhooksResource(self.http)
        self.tokens = TokensResource(self.http)
        self.billing = BillingResource(self.http)
        self.audit = AuditResource(self.http)
        self.catalog = CatalogResource(self.http)
        self.actions = ActionsResource(self.http)
        self.organizations = OrganizationsResource(self.http)
        self.projects = ProjectsResource(self.http)
        self.snapshots = SnapshotsResource(self.http)
        self.golden_images = GoldenImagesResource(self.http)
        self.floating_ips = FloatingIpsResource(self.http)

    def __repr__(self) -> str:
        return f"Vps4YouClient(base_url={self.http.base_url!r}, api_key='[REDACTED]')"

    def wait_for_action(self, action_id: str, **kwargs: Any) -> dict[str, Any]:
        return self.actions.wait_until_done(action_id, **kwargs)

    def wait_for_vps_ready(self, vps_id: int | str, **kwargs: Any) -> dict[str, Any]:
        return self.vps.wait_until_ready(vps_id, **kwargs)
