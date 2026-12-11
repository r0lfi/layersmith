"""Scanner selection.

LAYERSMITH_SCANNER picks the scanner:

    auto    (default) use a scanner if one is reachable, otherwise none
    none    never scan

Additional scanners register themselves in SCANNERS. `auto` means an
operator who starts the optional scanner container gets scanning without
editing configuration, and everyone else gets a LayerSmith that builds
images and says clearly that it is not scanning them.

Nothing outside this package names a particular scanner. Callers ask the
settings for a scanner, check `available()`, and work through
ScannerBackend.
"""

from layersmith.scanners.base import (  # noqa: F401
    INPUT_IMAGE_ARCHIVE, INPUT_IMAGE_REFERENCE, MISCONFIGURATION, SECRET, SEVERITIES, VULNERABILITY,
    DatabaseInfo, Finding, SbomResult, ScanResult, ScannerBackend, ScannerError, ScannerUnavailable,
)
import threading
import time

from layersmith.scanners.none import NoneScanner
from layersmith.scanners.trivy import TrivyScanner

#: name -> factory taking Settings. Order is the `auto` preference order;
#: `none` is the fallback and is never chosen by preference.
SCANNERS = {
    "trivy": lambda settings: TrivyScanner(settings),
    "none": lambda settings: NoneScanner(),
}


def make_scanner(settings) -> ScannerBackend:
    """Return the configured scanner, or NoneScanner when there is none.

    Like build backend selection, this never fails on an unusable scanner:
    the scanner is returned anyway so the Settings page can explain what is
    wrong instead of the application refusing to start.
    """
    choice = (getattr(settings, "scanner", None) or "auto").lower()
    if choice in SCANNERS:
        return SCANNERS[choice](settings)
    if choice != "auto":
        raise ValueError(
            f"LAYERSMITH_SCANNER must be auto, {' or '.join(SCANNERS)}, not {choice!r}"
        )

    for name, factory in SCANNERS.items():
        if name == "none":
            continue
        scanner = factory(settings)
        if scanner.available()[0]:
            return scanner
    return NoneScanner()


def probe_all(settings) -> list[dict]:
    """Availability of every scanner, for the Settings page."""
    results = []
    for name, factory in SCANNERS.items():
        scanner = factory(settings)
        available, detail = scanner.available()
        results.append({"name": name, "available": available, "detail": detail})
    return results


def describe(settings) -> dict:
    """Scanner status for the API: what is in use and what it can do."""
    scanner = make_scanner(settings)
    available, detail = scanner.available()
    database = scanner.database_info()
    return {
        "name": scanner.name,
        "selection": (getattr(settings, "scanner", None) or "auto").lower(),
        "available": available,
        "detail": detail,
        "version": scanner.version(),
        "supported_kinds": list(scanner.supported_kinds),
        "supports_sbom": scanner.supports_sbom,
        "scan_after_build": bool(getattr(settings, "scan_after_build", False)) and available,
        "database": {
            "version": database.version,
            "updated_at": database.updated_at.isoformat() if database.updated_at else None,
            "offline": database.offline,
            "detail": database.detail,
        },
        "scanners": probe_all(settings),
    }


#: How long a status snapshot is served before it is refreshed in the background,
#: and how long a request waits for a refresh before it gets the older snapshot.
STATUS_TTL = 60
STATUS_WAIT = 2.0
_status_lock = threading.Lock()
_status: dict[tuple, dict] = {}  # key -> {"at": monotonic, "value": dict | None, "thread": Thread | None}


def _status_key(settings) -> tuple:
    return (getattr(settings, "scanner", None), getattr(settings, "scanner_timeout", None),
            tuple(sorted((getattr(settings, "scanner_options", None) or {}).items())))


def describe_cached(settings, wait: float = STATUS_WAIT) -> dict:
    """describe(), without ever holding a request for the scanner.

    Probing a scanner can mean starting a container, which on a busy host takes
    long. The status is refreshed in a background thread; a request waits at
    most `wait` seconds for it and otherwise gets the previous snapshot, or,
    before the first one exists, a status that says the check is still running.
    """
    key = _status_key(settings)
    with _status_lock:
        entry = _status.setdefault(key, {"at": 0.0, "value": None, "thread": None})
        stale = time.monotonic() - entry["at"] >= STATUS_TTL
        if stale and not (entry["thread"] and entry["thread"].is_alive()):
            def refresh():
                try:
                    value = describe(settings)
                except Exception as exc:  # noqa: BLE001 - a status page must not fail
                    value = {**_checking(settings), "checking": False, "detail": f"Scanner check failed: {exc}"}
                with _status_lock:
                    entry.update(at=time.monotonic(), value=value)
            entry["thread"] = threading.Thread(target=refresh, name="scanner-status", daemon=True)
            entry["thread"].start()
        thread, value = entry["thread"], entry["value"]
    if stale and thread is not None:
        thread.join(wait)
        with _status_lock:
            value = entry["value"] or value
    return value if value is not None else _checking(settings)


def _checking(settings) -> dict:
    selection = (getattr(settings, "scanner", None) or "auto").lower()
    return {
        "name": selection if selection in SCANNERS else "none", "selection": selection,
        "available": False, "checking": True,
        "detail": "Checking the scanner; this page updates when the check is done.",
        "version": "", "supported_kinds": [], "supports_sbom": False, "scan_after_build": False,
        "database": {"version": None, "updated_at": None, "offline": False, "detail": ""},
        "scanners": [],
    }


def forget_status() -> None:
    """Drop every snapshot (tests, and after a scan updated the database)."""
    with _status_lock:
        _status.clear()


def airgap_components() -> dict[str, dict]:
    """Offline behaviour of every scanner that has one, for the air-gap component list."""
    import sys

    out = {}
    for cls in (TrivyScanner, NoneScanner):
        component = getattr(sys.modules[cls.__module__], "AIRGAP_COMPONENT", None)
        if component:
            out[f"scanner-{cls.name}"] = component
    return out
