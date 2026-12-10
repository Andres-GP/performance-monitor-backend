"""Vigilante de conexión EA ↔ monitor con avisos por correo (branding AlphacaHub).

Cada estrategia activa del registro envía heartbeats periódicos. Si el último heartbeat es más
antiguo que el umbral, la estrategia se considera DESCONECTADA del monitor: se abre una alerta
`CONNECTION_LOST` y se envía UN correo. Cuando los heartbeats vuelven, se resuelve la alerta y se
envía un correo de reconexión. El estado vive en la tabla `alert` (índice único de alertas activas),
así un reinicio del backend no repite correos.

La desconexión del monitor no detiene la estrategia: el EA sigue operando y guarda los eventos en su
cola local; al reconectar los reenvía y reconcilia el historial del broker (no quedan huecos).
"""
from __future__ import annotations

import html
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

UTC = timezone.utc
logger = logging.getLogger(__name__)
RULE_KEY = "CONNECTION_LOST"
DEFAULT_THRESHOLD_MINUTES = 10


@dataclass(frozen=True)
class ConnectionAction:
    kind: str  # "lost" | "restored"
    strategy_id: str
    last_heartbeat_at: datetime | None
    alert_id: Any = None


def threshold_minutes() -> int:
    try:
        return max(2, int(os.getenv("CONNECTION_LOST_AFTER_MINUTES", DEFAULT_THRESHOLD_MINUTES)))
    except ValueError:
        return DEFAULT_THRESHOLD_MINUTES


def _as_utc(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def evaluate_connections(
    strategy_ids: Iterable[str],
    last_heartbeats: dict[str, Any],
    open_alerts: dict[str, Any],
    *,
    now: datetime,
    threshold: timedelta,
) -> list[ConnectionAction]:
    """Decide qué avisar. Una estrategia sin ningún heartbeat histórico no se considera desconectada."""
    actions: list[ConnectionAction] = []
    for strategy_id in strategy_ids:
        last = _as_utc(last_heartbeats.get(strategy_id))
        if last is None:
            continue
        stale = now - last > threshold
        if stale and strategy_id not in open_alerts:
            actions.append(ConnectionAction("lost", strategy_id, last))
        elif not stale and strategy_id in open_alerts:
            actions.append(ConnectionAction("restored", strategy_id, last, open_alerts[strategy_id]))
    return actions


def _fmt(dt: datetime | None) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if dt else "—"


def render_email(action: ConnectionAction, strategy: Any, now: datetime) -> tuple[str, str]:
    """Correo HTML claro con la identidad visual de AlphacaHub."""
    sid = html.escape(action.strategy_id)
    broker = html.escape(str(getattr(strategy, "broker", "") or getattr(strategy, "portfolio_id", "")))
    vehicle = html.escape(str(getattr(strategy, "vehicle", "")))
    minutes = int((now - action.last_heartbeat_at).total_seconds() // 60) if action.last_heartbeat_at else 0
    if action.kind == "lost":
        subject = f"⚠️ AlphacaHub · {action.strategy_id} se desconectó del monitor"
        badge, accent = "DESCONECTADA", "#f0b2a9"
        headline = "Tu estrategia dejó de comunicarse con el performance monitor"
        body = (
            f"<p>No recibimos señales de vida de <b>{sid}</b> desde <b>{_fmt(action.last_heartbeat_at)}</b> "
            f"(hace {minutes} minutos).</p>"
            "<p><b>La estrategia sigue operando con normalidad.</b> Mientras dure la desconexión, el EA guarda "
            "cada operación y evento en su cola local y, al reconectarse, los envía junto con la reconciliación "
            "del historial del broker para que el monitor no tenga huecos.</p>"
            "<p style='margin-top:18px'><b>Es importante restablecer la conexión cuanto antes:</b></p>"
            "<ol style='padding-left:18px;line-height:1.7'>"
            "<li>Comprueba que el VPS está encendido y que el terminal MetaTrader está abierto y conectado.</li>"
            "<li>Verifica que el EA sigue cargado en su gráfico (icono de birrete en la esquina superior derecha).</li>"
            "<li>Revisa en <i>Herramientas → Opciones → Asesores Expertos</i> que la URL del monitor sigue en la lista de WebRequest permitidos.</li>"
            "<li>Consulta la pestaña <i>Expertos</i> del terminal por errores de red.</li></ol>"
        )
    else:
        subject = f"✅ AlphacaHub · {action.strategy_id} volvió a conectarse"
        badge, accent = "RECONECTADA", "#a4e6b4"
        headline = "La conexión con el performance monitor se restableció"
        body = (
            f"<p><b>{sid}</b> vuelve a enviar señales de vida (último heartbeat {_fmt(action.last_heartbeat_at)}).</p>"
            "<p>El EA reenviará automáticamente los eventos pendientes de su cola y reconciliará el historial "
            "del broker. Si en unos minutos ves trades faltantes en el monitor, revisa la pestaña <i>Expertos</i>.</p>"
        )
    html_body = f"""<!DOCTYPE html><html><body style="margin:0;background:#0b120f;font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#edf4ef">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#0b120f;padding:28px 12px"><tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;background:#131e18;border:1px solid #23342b;border-radius:14px;overflow:hidden">
<tr><td style="padding:22px 28px;border-bottom:1px solid #23342b">
<span style="display:inline-block;width:30px;height:30px;line-height:30px;text-align:center;border-radius:9px;background:#c8f5a8;color:#0d1512;font-weight:800">A</span>
<span style="margin-left:10px;font-size:17px;font-weight:700;color:#edf4ef">AlphacaHub</span>
<span style="margin-left:6px;font-size:12px;color:#8fa198">· Alphaca Capital · Performance monitor</span></td></tr>
<tr><td style="padding:26px 28px 8px">
<span style="display:inline-block;padding:4px 10px;border-radius:999px;border:1px solid {accent};color:{accent};font-size:11px;letter-spacing:.08em;font-weight:700">{badge}</span>
<h1 style="margin:14px 0 6px;font-size:22px;line-height:1.3;color:#edf4ef">{headline}</h1>
<p style="margin:0;color:#8fa198;font-size:13px">{sid} · {broker} · {vehicle}</p></td></tr>
<tr><td style="padding:8px 28px 24px;font-size:14px;line-height:1.6;color:#dce7df">{body}</td></tr>
<tr><td style="padding:16px 28px;background:#0f1813;border-top:1px solid #23342b;font-size:11px;color:#7f9185">
Aviso automático del performance monitor de AlphacaHub · {_fmt(now)}. Solo recibirás un correo por desconexión y otro al reconectar.</td></tr>
</table></td></tr></table></body></html>"""
    return subject, html_body


# Fallback state when the canonical `alert` table is not writable (e.g. RLS with a
# non-service key): remember notified disconnections for the life of the process so
# the user still gets exactly one "lost" and one "restored" e-mail.
_MEMORY_OPEN_ALERTS: dict[str, str] = {}


def _latest_heartbeats(client, strategy_ids: Iterable[str], registry=None) -> dict[str, Any]:
    latest: dict[str, Any] = {}
    for strategy_id in strategy_ids:
        try:
            rows = (client.table("heartbeat").select("ts").eq("strategy_id", strategy_id)
                    .order("ts", desc=True).limit(1).execute().data or [])
        except Exception:  # noqa: BLE001 - canonical schema unavailable
            logger.warning("Canonical heartbeat lookup failed for %s", strategy_id, exc_info=True)
            rows = []
        latest[strategy_id] = rows[0]["ts"] if rows else None
    missing = [sid for sid, ts in latest.items() if ts is None]
    if missing and registry is not None:
        # Legacy `strategies.last_heartbeat` is updated by /heartbeat for every EA name
        # (e.g. ALPHACA_GOTOBI_DWX_USDJPY_USDJPY_M5); map it to the canonical id by prefix.
        try:
            rows = client.table("strategies").select("strategy_id,last_heartbeat").execute().data or []
        except Exception:  # noqa: BLE001
            logger.warning("Legacy heartbeat lookup failed", exc_info=True)
            rows = []
        for row in rows:
            matched = registry.match_strategy(str(row.get("strategy_id") or ""))
            ts = _as_utc(row.get("last_heartbeat"))
            if matched is None or matched.id not in missing or ts is None:
                continue
            current = _as_utc(latest.get(matched.id))
            if current is None or ts > current:
                latest[matched.id] = ts
    return latest


def _open_alerts(client) -> dict[str, Any]:
    try:
        rows = (client.table("alert").select("id,strategy_id").eq("rule_key", RULE_KEY)
                .in_("status", ["open", "ack"]).execute().data or [])
        found = {row["strategy_id"]: row["id"] for row in rows if row.get("strategy_id")}
    except Exception:  # noqa: BLE001
        logger.warning("Canonical alert lookup failed; using in-memory connection state", exc_info=True)
        found = {}
    return {**_MEMORY_OPEN_ALERTS, **found}


def run_connection_watchdog(
    client,
    registry,
    send_email: Callable[[str, str], Any],
    *,
    now: datetime | None = None,
) -> list[ConnectionAction]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    active = {s.id: s for s in registry.strategies if getattr(s, "lifecycle", "active") == "active"}
    actions = evaluate_connections(active, _latest_heartbeats(client, active, registry), _open_alerts(client),
                                   now=now, threshold=timedelta(minutes=threshold_minutes()))
    for action in actions:
        strategy = active[action.strategy_id]
        try:
            if action.kind == "lost":
                client.table("alert").insert({
                    "rule_key": RULE_KEY, "strategy_id": action.strategy_id, "severity": "critical",
                    "status": "open", "first_seen": now.isoformat(), "last_seen": now.isoformat(), "count": 1,
                    "context": {"last_heartbeat_at": _fmt(action.last_heartbeat_at),
                                "threshold_minutes": threshold_minutes()},
                }).execute()
            elif not str(action.alert_id).startswith("memory:"):
                client.table("alert").update({"status": "resolved", "resolved_at": now.isoformat(),
                                              "last_seen": now.isoformat()}).eq("id", action.alert_id).execute()
        except Exception:  # noqa: BLE001 - never let storage problems silence the e-mail
            logger.warning("Could not persist %s alert for %s; tracking it in memory",
                           action.kind, action.strategy_id, exc_info=True)
        if action.kind == "lost":
            _MEMORY_OPEN_ALERTS[action.strategy_id] = f"memory:{action.strategy_id}"
        else:
            _MEMORY_OPEN_ALERTS.pop(action.strategy_id, None)
        subject, body = render_email(action, strategy, now)
        send_email(subject, body)
    return actions


def send_html_email(subject: str, html_body: str) -> bool:
    """Envía vía Resend a ALERT_EMAIL_TO. Devuelve False (sin excepción) si no está configurado."""
    api_key, to = os.getenv("RESEND_API_KEY"), os.getenv("ALERT_EMAIL_TO")
    if not api_key or not to:
        return False
    import resend  # noqa: PLC0415

    resend.api_key = api_key
    resend.Emails.send({"from": os.getenv("RESEND_FROM_EMAIL", "onboarding@resend.dev"), "to": [to],
                        "subject": subject, "html": html_body})
    return True
