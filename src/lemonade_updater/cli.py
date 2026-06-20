"""Click CLI surface for lemonade-updater.

The CLI is the entry point used by cron and by manual operators. A Run
is a single execution of this CLI; all persistence lives in state.db.
"""

from __future__ import annotations

import click

from lemonade_updater import __version__


@click.group()
@click.version_option(__version__, prog_name="lemonade-updater", message="%(prog)s %(version)s")
def main() -> None:
    """lemonade-updater keeps the Fork current with Upstream via LLM-assisted Rebase."""


if __name__ == "__main__":
    main()
