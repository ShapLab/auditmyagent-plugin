"""AuditMyAgent: audit trails for every change an agent makes."""

__version__ = "0.1.1"


def main() -> None:
    from auditmyagent.cli import main as cli_main

    raise SystemExit(cli_main())
