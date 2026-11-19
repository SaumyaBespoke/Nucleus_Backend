"""The leave HR bootstrap command is retired.

HR Admin is ``nc_user.accessLevel`` 5. This file does not open a database
session and does not call a command that would.
"""

import pytest

import services.leave.commands as commands


def test_bootstrap_command_is_not_registered():
    assert not hasattr(commands, "bootstrap_hr_reviewer")
    assert not hasattr(commands, "run_bootstrap_command")
    assert not hasattr(commands, "BootstrapError")

    with pytest.raises(SystemExit) as caught:
        commands.main(["bootstrap-hr-reviewer"])

    assert caught.value.code == 2
