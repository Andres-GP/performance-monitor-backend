from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.monitoring import connection_watchdog as wd
from app.monitoring.strategies import load_registry

UTC = timezone.utc
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def test_evaluate_lost_restored_and_never_seen():
    actions = wd.evaluate_connections(
        ["A", "B", "C", "D"],
        {"A": NOW - timedelta(minutes=30), "B": NOW - timedelta(minutes=1), "C": None, "D": NOW - timedelta(minutes=2)},
        {"B": 7, "D": 9},
        now=NOW, threshold=timedelta(minutes=10),
    )
    by = {a.strategy_id: a for a in actions}
    assert by["A"].kind == "lost"
    assert by["B"].kind == "restored" and by["B"].alert_id == 7
    assert "C" not in by, "sin heartbeat histórico no es una desconexión"
    assert by["D"].kind == "restored"
    # Ya abierta y aún desconectada: no se repite el correo.
    assert wd.evaluate_connections(["A"], {"A": NOW - timedelta(hours=3)}, {"A": 1}, now=NOW, threshold=timedelta(minutes=10)) == []


def test_email_is_branded_clear_and_escaped():
    strategy = SimpleNamespace(broker="axi", vehicle="USDJPY", portfolio_id="P_AXI")
    action = wd.ConnectionAction("lost", "GOTOBI<x>", NOW - timedelta(minutes=12))
    subject, body = wd.render_email(action, strategy, NOW)
    assert "AlphacaHub" in subject and "desconectó" in subject
    assert "AlphacaHub" in body and "DESCONECTADA" in body and "sigue operando" in body
    assert "GOTOBI&lt;x&gt;" in body and "GOTOBI<x>" not in body
    assert "hace 12 minutos" in body
    subject2, body2 = wd.render_email(wd.ConnectionAction("restored", "G", NOW), strategy, NOW)
    assert "volvió a conectarse" in subject2 and "RECONECTADA" in body2


class _Query:
    def __init__(self, store, table):
        self.store, self.table, self.filters, self.op, self.payload = store, table, {}, "select", None

    def select(self, *_):
        return self

    def eq(self, key, value):
        self.filters[key] = value
        return self

    def in_(self, key, values):
        self.filters[key] = set(values)
        return self

    def order(self, *_args, **_kw):
        return self

    def limit(self, *_):
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def execute(self):
        rows = self.store[self.table]
        if self.op == "insert":
            rows.append({"id": len(rows) + 1, **self.payload})
            return SimpleNamespace(data=[rows[-1]])
        match = [r for r in rows if all((r.get(k) in v) if isinstance(v, set) else r.get(k) == v for k, v in self.filters.items())]
        if self.op == "update":
            for r in match:
                r.update(self.payload)
        if self.table == "heartbeat":
            match = sorted(match, key=lambda r: r["ts"], reverse=True)[:1]
        return SimpleNamespace(data=match)


class _Client:
    def __init__(self, store):
        self.store = store

    def table(self, name):
        return _Query(self.store, name)


def test_run_watchdog_sends_one_email_per_episode_and_skips_retired(monkeypatch):
    registry = load_registry()
    active = registry.strategies[0].model_copy(update={"lifecycle": "active"})
    active_id = active.id
    retired = registry.strategies[1].model_copy(update={"lifecycle": "retired"})
    registry = registry.model_copy(update={"strategies": [active, retired]})
    store = {"heartbeat": [{"strategy_id": active_id, "ts": (NOW - timedelta(minutes=45)).isoformat()},
                           {"strategy_id": retired.id, "ts": (NOW - timedelta(days=3)).isoformat()}],
             "alert": []}
    sent = []
    send = lambda subject, body: sent.append(subject)  # noqa: E731

    wd.run_connection_watchdog(_Client(store), registry, send, now=NOW)
    assert len(sent) == 1 and active_id in sent[0]
    assert store["alert"][0]["rule_key"] == "CONNECTION_LOST" and store["alert"][0]["status"] == "open"

    wd.run_connection_watchdog(_Client(store), registry, send, now=NOW + timedelta(minutes=5))
    assert len(sent) == 1, "no se repite mientras siga desconectada"

    store["heartbeat"].append({"strategy_id": active_id, "ts": (NOW + timedelta(minutes=9)).isoformat()})
    wd.run_connection_watchdog(_Client(store), registry, send, now=NOW + timedelta(minutes=10))
    assert len(sent) == 2 and "volvió" in sent[1]
    assert store["alert"][0]["status"] == "resolved"


def test_send_html_email_without_config_is_noop(monkeypatch):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    assert wd.send_html_email("s", "<p>x</p>") is False


class _RlsClient(_Client):
    """Canonical tables readable but empty; writes to `alert` rejected (RLS, non-service key)."""

    def table(self, name):
        query = _Query(self.store, name)
        if name == "alert":
            original = query.execute

            def execute():
                if query.op in {"insert", "update"}:
                    raise RuntimeError("new row violates row-level security policy for table \"alert\"")
                return original()

            query.execute = execute
        return query


def test_watchdog_falls_back_to_legacy_heartbeats_and_memory_state(monkeypatch):
    monkeypatch.setattr(wd, "_MEMORY_OPEN_ALERTS", {})
    registry = load_registry()
    gotobi_dwx = next(s for s in registry.strategies if s.id == "GOTOBI_USDJPY_DWX").model_copy(update={"lifecycle": "active"})
    registry = registry.model_copy(update={"strategies": [gotobi_dwx]})
    # Legacy row keyed by the EA name; the more generic ALPACA_GOTOBI_ prefix must not steal it.
    store = {"heartbeat": [], "alert": [], "strategies": [
        {"strategy_id": "ALPHACA_GOTOBI_DWX_USDJPY_USDJPY_M5", "last_heartbeat": (NOW - timedelta(minutes=40)).isoformat()},
        {"strategy_id": "ALPHACA_GOTOBI_USDJPY_USDJPY_M5", "last_heartbeat": NOW.isoformat()},
    ]}
    sent = []
    send = lambda subject, body: sent.append(subject)  # noqa: E731

    wd.run_connection_watchdog(_RlsClient(store), registry, send, now=NOW)
    assert len(sent) == 1 and "GOTOBI_USDJPY_DWX" in sent[0] and "desconectó" in sent[0]

    wd.run_connection_watchdog(_RlsClient(store), registry, send, now=NOW + timedelta(minutes=1))
    assert len(sent) == 1, "el estado en memoria evita repetir el correo"

    store["strategies"][0]["last_heartbeat"] = (NOW + timedelta(minutes=2)).isoformat()
    wd.run_connection_watchdog(_RlsClient(store), registry, send, now=NOW + timedelta(minutes=3))
    assert len(sent) == 2 and "volvió" in sent[1]
    assert wd._MEMORY_OPEN_ALERTS == {}
