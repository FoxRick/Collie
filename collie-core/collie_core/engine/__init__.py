"""Construction boundary for Collie's agent engine."""


def build_agent_loop(**services):
    from .desktop import build_desktop_loop
    from .metadata import upstream_active

    upstream_active()
    return build_desktop_loop(**services)


__all__ = ["build_agent_loop"]
