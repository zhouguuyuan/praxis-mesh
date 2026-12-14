"""Thin public harness CLI contracts, without account queries/SeatMux/models."""
import pytest

from praxismesh.cli import parser
from praxismesh.integrations import SEATMUX_AGENTS


@pytest.mark.parametrize('agent', ['antigravity', 'agy', 'claude', 'cc', 'claude-code', 'codex'])
def test_seatmux_cli_exposes_same_public_agents(agent):
    args = parser().parse_args(['run', 'synthetic-task', '--runtime', 'seatmux',
                               '--seatmux-agent', agent, '--seatmux-account', 'fixture-account',
                               '--model', 'explicit-model'])
    assert args.seatmux_agent == agent and agent in SEATMUX_AGENTS
    assert args.seatmux_account == 'fixture-account'
    assert args.model == 'explicit-model'


def test_seatmux_cli_default_keeps_external_auto_policy():
    args = parser().parse_args(['run', 'synthetic-task', '--runtime', 'seatmux', '--seatmux-agent', 'antigravity'])
    assert args.seatmux_account == 'auto'
    assert args.model is None  # The same Runtime rejects missing required inputs before launch.


def test_seatmux_cli_rejects_unknown_harness(capsys):
    with pytest.raises(SystemExit) as error:
        parser().parse_args(['run', 'synthetic-task', '--runtime', 'seatmux', '--seatmux-agent', 'shell'])
    assert error.value.code == 2
    assert 'invalid choice' in capsys.readouterr().err


def test_seatmux_cli_does_not_expose_tool_permission_override(capsys):
    with pytest.raises(SystemExit) as error:
        parser().parse_args(['run', 'synthetic-task', '--runtime', 'seatmux', '--seatmux-agent', 'antigravity',
                             '--allow-tool', 'run_command'])
    assert error.value.code == 2
    assert 'unrecognized arguments' in capsys.readouterr().err
