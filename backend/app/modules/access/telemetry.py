"""Access telemetry (FR-ACC-18): audit events by kind and verdict, and the number of
departments one scope covers. Labels are fixed names only: no user, department or document id."""

from prometheus_client import Counter, Histogram

from app.core.metrics import REGISTRY

# kind: cross_department_search, admin_chat_read, membership_changed, classification_changed,
# department_created/archived/purged, access_denied. verdict: audit, deny.
EVENTS = Counter(
    "access_events_total",
    "Access audit events by kind and verdict.",
    ["kind", "verdict"],
    registry=REGISTRY,
)
# How wide a search fans out (NFR-ACC-01 is set for up to 10 collections).
SCOPE_DEPARTMENTS = Histogram(
    "access_scope_departments",
    "Departments in a resolved search scope.",
    buckets=(0, 1, 2, 3, 5, 10, 20),
    registry=REGISTRY,
)


def count(kind: str, denied: bool) -> None:
    EVENTS.labels(kind, "deny" if denied else "audit").inc()
