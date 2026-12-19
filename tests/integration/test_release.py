"""Exercise the actual release job and one compatible schema rollback."""

import pytest
from alembic import command
from alembic.config import Config

from integrateiq.core.config import Settings
from integrateiq.workers.migrate import main


@pytest.mark.integration
def test_release_from_prior_revision_and_repeated_upgrade(
    empty_database: Settings,
) -> None:
    config = Config("alembic.ini")
    command.upgrade(config, "0018")
    main()
    main()
    command.downgrade(config, "0018")
    main()
