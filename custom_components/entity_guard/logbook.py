"""Logbook describers for Entity Guard."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback

from .const import (
    DOMAIN,
    EVENT_CANCELLED,
    EVENT_ENFORCED,
    EVENT_LOOP_DETECTED,
    EVENT_SKIPPED,
    EVENT_SUPPRESSED,
    EVENT_UNREACHABLE,
    EVENT_VERIFIED,
)


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, Any]]], None],
) -> None:
    """Describe Entity Guard events for the logbook."""

    @callback
    def _describe_enforced(event: Event) -> dict[str, Any]:
        data = event.data
        target_state = data.get("target") or "target"
        target_entity_id = data.get("target_entity_id") or data.get("entity_id")
        rule_entity_id = data.get("entity_id")
        rule_name = data.get("rule_name") or "Entity Guard"
        return {
            "name": rule_name,
            "message": f"enforced {target_entity_id} → {target_state}",
            "entity_id": rule_entity_id,
            "domain": DOMAIN,
        }

    @callback
    def _describe_skipped(event: Event) -> dict[str, Any]:
        data = event.data
        entity_id = data.get("entity_id")
        reason = data.get("reason", "skipped")
        rule_name = data.get("rule_name") or "Entity Guard"
        return {
            "name": rule_name,
            "message": f"skipped {entity_id} ({reason})",
            "entity_id": entity_id,
            "domain": DOMAIN,
        }

    @callback
    def _describe_verified(event: Event) -> dict[str, Any]:
        data = event.data
        target_state = data.get("target") or "target"
        target_entity_id = data.get("target_entity_id") or data.get("entity_id")
        rule_entity_id = data.get("entity_id")
        rule_name = data.get("rule_name") or "Entity Guard"
        attempts = data.get("attempts")
        suffix = f" ({attempts} attempts)" if attempts else ""
        return {
            "name": rule_name,
            "message": f"verified {target_entity_id} → {target_state}{suffix}",
            "entity_id": rule_entity_id,
            "domain": DOMAIN,
        }

    @callback
    def _describe_unreachable(event: Event) -> dict[str, Any]:
        data = event.data
        target_state = data.get("target") or "target"
        target_entity_id = data.get("target_entity_id") or data.get("entity_id")
        rule_entity_id = data.get("entity_id")
        rule_name = data.get("rule_name") or "Entity Guard"
        return {
            "name": rule_name,
            "message": f"could not reach {target_entity_id} → {target_state}",
            "entity_id": rule_entity_id,
            "domain": DOMAIN,
        }

    @callback
    def _describe_cancelled(event: Event) -> dict[str, Any]:
        data = event.data
        target_state = data.get("target") or "target"
        target_entity_id = data.get("target_entity_id") or data.get("entity_id")
        rule_entity_id = data.get("entity_id")
        rule_name = data.get("rule_name") or "Entity Guard"
        reason = data.get("reason") or "condition changed"
        return {
            "name": rule_name,
            "message": (
                f"verify cancelled for {target_entity_id} → {target_state} ({reason})"
            ),
            "entity_id": rule_entity_id,
            "domain": DOMAIN,
        }

    @callback
    def _describe_loop_detected(event: Event) -> dict[str, Any]:
        data = event.data
        rule_name = data.get("rule_name") or "Entity Guard"
        # Branch on cause like the loop notification does (rule_engine
        # _trigger_loop_protection); a missing cause is the classic rate limit.
        message = (
            "target never reached desired state — rule auto-suppressed"
            if data.get("cause") == "unreachable_loop"
            else "rate limit hit — rule auto-suppressed"
        )
        return {
            "name": rule_name,
            "message": message,
            "entity_id": data.get("entity_id"),
            "domain": DOMAIN,
        }

    @callback
    def _describe_suppressed(event: Event) -> dict[str, Any]:
        data = event.data
        rule_name = data.get("rule_name") or "Entity Guard"
        suppressed_until = data.get("suppressed_until")
        message = (
            f"rule suppressed until {suppressed_until}"
            if suppressed_until
            else "rule suppressed"
        )
        return {
            "name": rule_name,
            "message": message,
            "entity_id": data.get("entity_id"),
            "domain": DOMAIN,
        }

    async_describe_event(DOMAIN, EVENT_ENFORCED, _describe_enforced)
    async_describe_event(DOMAIN, EVENT_VERIFIED, _describe_verified)
    async_describe_event(DOMAIN, EVENT_UNREACHABLE, _describe_unreachable)
    async_describe_event(DOMAIN, EVENT_CANCELLED, _describe_cancelled)
    async_describe_event(DOMAIN, EVENT_SKIPPED, _describe_skipped)
    async_describe_event(DOMAIN, EVENT_LOOP_DETECTED, _describe_loop_detected)
    async_describe_event(DOMAIN, EVENT_SUPPRESSED, _describe_suppressed)
