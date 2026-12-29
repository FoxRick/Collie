"""Desktop protocol metadata for the active adapter, independent of candidate installs."""


def engine_info() -> dict[str, object]:
    # The adapted fork owns this API level. Installed nanobot-ai metadata may
    # describe a different distribution, especially during upgrade rehearsals.
    return {
        "source": "vendored",
        "version": "0.2.2",
        "capabilities": ["temporary_chat", "skills", "subagents"],
    }
