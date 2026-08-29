"""Post-deploy StrixHalo image refresh (best-effort).

The ``llamacpp-strixhalo`` backend builds its runtime image from
``Nathanw1014/strix-halo-llamacpp`` on demand inside the running
lemond container (custom_install source-build driver). This module
fires ``POST /v1/install`` so the image tracks the fork tip; the
server-side ``build-sha.txt`` gate makes the call a fast no-op when
the fork has not moved.

A failure here never rolls back the main deploy (lemond is already
up and smoke-tested) and never fails the Run -- it is logged and
appended to the run notes so operators can see it.
"""

from __future__ import annotations

import requests

from lemonade_updater import log

RECIPE = "llamacpp-strixhalo"
BACKEND = "vulkan-strixhalo"

STATUS_DISABLED = "disabled"
STATUS_SUCCESS = "success"


def update(base_url: str, *, enabled: bool, timeout_seconds: int = 3600) -> str:
    """Fire a non-streaming install of the StrixHalo backend.

    Returns a short status string: :data:`STATUS_DISABLED` when
    ``enabled`` is false, :data:`STATUS_SUCCESS` on HTTP 200, or
    ``failed: <reason>`` on any transport or HTTP error. Never
    raises -- this step is best-effort by design.

    Args:
        base_url: Base URL of the running lemonade server (e.g.
            ``http://localhost:13305``).
        enabled: When false, short-circuits without any network I/O.
        timeout_seconds: Client timeout. The server-side build-if-
            SHA-changed gate makes the common (unchanged) case fast,
            but a real source build can run for a long time, so the
            default is generous.

    Returns:
        One of ``"disabled"``, ``"success"``, or ``"failed: ...".
    """
    if not enabled:
        return STATUS_DISABLED
    try:
        resp = requests.post(
            base_url.rstrip("/") + "/v1/install",
            json={"recipe": RECIPE, "backend": BACKEND, "stream": False},
            timeout=timeout_seconds,
        )
    except requests.RequestException as exc:
        log.emit(
            "strixhalo_refresh_failed",
            level="warning",
            error=repr(exc),
        )
        return f"failed: {exc.__class__.__name__}"
    if resp.status_code == 200:
        log.emit("strixhalo_refresh", status="success")
        return STATUS_SUCCESS
    log.emit(
        "strixhalo_refresh_failed",
        level="warning",
        status_code=resp.status_code,
        body_tail=resp.text[-256:],
    )
    return f"failed: HTTP {resp.status_code}"


__all__ = [
    "BACKEND",
    "RECIPE",
    "STATUS_DISABLED",
    "STATUS_SUCCESS",
    "update",
]
