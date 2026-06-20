"""LLM conflict-resolver for lemonade-updater.

Per ADR-0001, this resolver's only tools are the six read-only
inspection tools defined in :mod:`lemonade_updater.resolver.tools`.
There is no generic shell-execution tool exposed to the LLM.

Public surface:

- :mod:`lemonade_updater.resolver.tools` -- Pydantic tool models + registry
- :mod:`lemonade_updater.resolver.prompt` -- base-context assembly
- :mod:`lemonade_updater.resolver.client` -- litellm wrapper
- :mod:`lemonade_updater.resolver.run`    -- resolution loop
- :mod:`lemonade_updater.resolver.errors` -- typed exceptions
"""
