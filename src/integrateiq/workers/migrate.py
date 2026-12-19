"""Run once from the release job using the migration identity."""

from alembic import command
from alembic.config import Config


def main() -> None:
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    command.check(config)


if __name__ == "__main__":
    main()
